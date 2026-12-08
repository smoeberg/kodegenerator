"""Read-only operator overview projection for canonical execution pipelines."""

from __future__ import annotations

from datetime import datetime, timezone
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, Query

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints.pipeline import _pipeline_context, _workflow_for_organization
from infrastructure.persistence.repositories import EventStore
from runtime.core import DORRuntime
from runtime.pipeline_orchestrator import PipelineOrchestrator
from runtime.pipeline_registry import get_pipeline_registry

router = APIRouter(prefix="/api/v1/execution", tags=["execution"])

_TERMINAL_STATES = {"released", "failed", "cancelled"}
_COMPLETED_TASK_STATES = {"succeeded", "success", "completed", "done"}

# Sources that cannot be joined onto a workflow id through an authoritative
# edge today. They are reported honestly instead of being guessed together.
_UNLINKED_SOURCES: dict[str, str] = {
    "task_executions": "no authoritative workflow_id edge on task execution receipts",
    "agent_logs": "content-addressed, not workflow-keyed",
    "artifacts": "project-keyed",
    "decisions": (
        "partial: gate decisions visible via the workflow snapshot's blocking gate"
    ),
}


def _orchestrator(dor: DORRuntime) -> PipelineOrchestrator:
    return get_pipeline_registry(dor).orchestrator


def _workflow_organization_id(workflow: Any) -> str | None:
    context = dict(getattr(workflow, "context", {}) or {})
    metadata = dict(getattr(workflow, "metadata", {}) or {})
    value = context.get("organization_id") or metadata.get("organization_id")
    return str(value) if value else None


def _workflow_project_id(workflow: Any) -> str | None:
    """Return only an explicit backend-owned Project -> Execution edge."""
    context = dict(getattr(workflow, "context", {}) or {})
    metadata = dict(getattr(workflow, "metadata", {}) or {})
    value = context.get("project_id") or metadata.get("project_id")
    return str(value) if value else None


def _task_counts(snapshot: Mapping[str, Any]) -> tuple[int, int]:
    """Return (total, open) task counts from a pipeline status snapshot."""
    raw_tasks = snapshot.get("tasks")
    tasks = list(raw_tasks) if isinstance(raw_tasks, list) else []
    open_count = 0
    for task in tasks:
        if (
            isinstance(task, dict)
            and str(task.get("status") or "").strip().lower()
            not in _COMPLETED_TASK_STATES
        ):
            open_count += 1
    return len(tasks), open_count


def _execution_summary(
    orchestrator: PipelineOrchestrator,
    workflow: Any,
) -> dict[str, Any]:
    """Project one workflow into the minimal operator-facing execution contract.

    `allowed_actions` is a read-only affordance projection. Mutation endpoints
    remain authoritative and revalidate every action when it is submitted.
    """
    snapshot = orchestrator.get_pipeline_status(workflow.id)
    task_total, task_open = _task_counts(snapshot)

    current_state = str(snapshot.get("current_state") or "unknown")
    terminal = current_state.strip().lower() in _TERMINAL_STATES
    blocker = orchestrator.get_blocking_gate(workflow.id)
    blocking_gate: dict[str, Any] | None = None
    rework: dict[str, Any] | None = None
    allowed_actions: list[str] = []
    action_required = "terminal" if terminal else "none"

    if blocker is not None:
        gate_id = str(blocker.get("gate_id") or "")
        decision = str(blocker.get("decision") or "pending")
        blocking_gate = {"gate_id": gate_id, "decision": decision}
        if decision == "pending":
            action_required = "human_decision"
            allowed_actions = ["approve", "reject"]
        elif decision == "rejected":
            rework_status = orchestrator.get_gate_rework_status(workflow.id, gate_id)
            rework_active = bool(rework_status.get("active"))
            rework_supported = bool(rework_status.get("supported"))
            rework = {
                "active": rework_active,
                "task_id": rework_status.get("task_id"),
                "task_type": rework_status.get("task_type"),
            }
            if rework_active:
                action_required = "rework_active"
            else:
                action_required = "rejected"
                if rework_supported:
                    allowed_actions.append("rework")
                allowed_actions.append("retry")
    elif not terminal and task_open:
        action_required = "work_in_progress"

    return {
        "workflow_id": str(snapshot.get("workflow_id") or workflow.id),
        "organization_id": _workflow_organization_id(workflow),
        "project_id": _workflow_project_id(workflow),
        "project_name": str(snapshot.get("project_name") or "—"),
        "current_state": current_state,
        "created_at": str(snapshot.get("created_at") or ""),
        "updated_at": str(snapshot.get("updated_at") or ""),
        "task_total": task_total,
        "task_open": task_open,
        "terminal": terminal,
        "blocking_gate": blocking_gate,
        "rework": rework,
        "allowed_actions": allowed_actions,
        "action_required": action_required,
    }


def _correlation_workflow_block(
    orchestrator: PipelineOrchestrator,
    workflow: Any,
) -> dict[str, Any]:
    """Project the authoritative pipeline snapshot for one workflow."""
    snapshot = orchestrator.get_pipeline_status(workflow.id)
    task_total, task_open = _task_counts(snapshot)
    blocker = orchestrator.get_blocking_gate(workflow.id)
    blocking_gate: dict[str, Any] | None = None
    if blocker is not None:
        blocking_gate = {
            "gate_id": str(blocker.get("gate_id") or ""),
            "decision": str(blocker.get("decision") or "pending"),
        }
    return {
        "workflow_id": str(snapshot.get("workflow_id") or workflow.id),
        "organization_id": _workflow_organization_id(workflow),
        "project_id": _workflow_project_id(workflow),
        "project_name": str(snapshot.get("project_name") or "—"),
        "current_state": str(snapshot.get("current_state") or "unknown"),
        "created_at": str(snapshot.get("created_at") or ""),
        "updated_at": str(snapshot.get("updated_at") or ""),
        "task_total": task_total,
        "task_open": task_open,
        "blocking_gate": blocking_gate,
    }


def _correlation_event_row(event: Any) -> dict[str, Any]:
    """Project one recorded event without ever exposing its metadata payload."""
    return {
        "event_id": str(event.id),
        "event_type": str(getattr(event.event_type, "name", event.event_type)),
        "aggregate_id": event.aggregate_id,
        "aggregate_type": event.aggregate_type,
        "actor_id": event.actor_id,
        "timestamp": event.timestamp.isoformat() if event.timestamp else None,
        "correlation_id": event.correlation_id,
        "causation_id": event.causation_id,
        "sequence": event.sequence,
        "schema_version": event.schema_version,
    }


@router.get("/{workflow_id}/correlation")
def get_execution_correlation(
    workflow_id: str,
    organization_id: str = Query(...),
    limit: int = Query(200, ge=1, le=500),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Follow one execution's evidence chain across DOR's recorded sources.

    Read-only correlation projection for issue #348: the authoritative
    pipeline snapshot plus the tenant-scoped, sequence-ordered event chain
    from the event store, without any metadata payloads. Sources without an
    authoritative edge to the workflow are named as gaps, never guessed.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    orchestrator = get_pipeline_registry(
        dor, organization_id=organization_id
    ).orchestrator
    orchestrator._restore()
    workflow = _workflow_for_organization(orchestrator, workflow_id, organization_id)
    workflow_block = _correlation_workflow_block(orchestrator, workflow)

    with dor.database.session(context.organization_id) as session:
        recorded = EventStore(session).for_aggregate(workflow_id, organization_id)

    events = [_correlation_event_row(event) for event in recorded]
    truncated = len(events) > limit
    events = events[:limit]

    return {
        "workflow": workflow_block,
        "events": events,
        "event_count": len(events),
        "total_recorded_events": len(recorded),
        "truncated": truncated,
        "limit": limit,
        "unlinked": {name: reason for name, reason in _UNLINKED_SOURCES.items()},
        "freshness": {
            "source": "pipeline runtime snapshot + event store",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        },
    }


@router.get("")
def list_executions(
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> list[dict[str, Any]]:
    """List canonical pipeline summaries owned by the authenticated organization."""
    organization_id = current_user.organization_id
    if not organization_id:
        return []

    orchestrator = _orchestrator(dor)
    # API and workers can be separate processes; refresh the durable snapshot so
    # the overview is based on the same persisted pipeline authority as workers.
    orchestrator._restore()

    summaries = [
        _execution_summary(orchestrator, workflow)
        for workflow in orchestrator._workflows.values()
        if _workflow_organization_id(workflow) == organization_id
    ]
    summaries.sort(key=lambda item: item["updated_at"], reverse=True)
    return summaries
