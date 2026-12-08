"""Read-only operator overview projection for canonical execution pipelines."""

from __future__ import annotations

from datetime import datetime, timezone
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, tuple_

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints.pipeline import _pipeline_context, _workflow_for_organization
from infrastructure.persistence.models import EventModel
from infrastructure.persistence.repositories import EventStore
from infrastructure.persistence.worker_identity_models import (
    WorkerServiceIdentityModel,
)
from infrastructure.runtime.queue import QueueMessageModel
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

_QUEUE_ROW_LIMIT = 100
_MAX_LAST_ERROR_CHARS = 200
_FEED_ROW_LIMIT = 100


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


def _queue_row(row: QueueMessageModel, now: datetime) -> dict[str, Any]:
    """Project one queued message without its payload (redaction principle)."""
    lease_state = "none"
    if row.lease_until is not None:
        lease_until = row.lease_until
        if lease_until.tzinfo is None:
            lease_until = lease_until.replace(tzinfo=timezone.utc)
        lease_state = "active" if lease_until > now else "expired"
    last_error = (row.last_error or "").strip()
    return {
        "message_id": row.id,
        "topic": row.topic,
        "status": row.status,
        "attempts": row.attempts,
        "worker_id": row.worker_id,
        "lease_until": row.lease_until.isoformat() if row.lease_until else None,
        "lease_state": lease_state,
        "last_error": last_error[:_MAX_LAST_ERROR_CHARS] or None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _event_feed_row(row: EventModel) -> dict[str, Any]:
    """Project one persisted event without its metadata payload."""
    return {
        "event_id": row.id,
        "event_type": row.event_type,
        "aggregate_id": row.aggregate_id,
        "aggregate_type": row.aggregate_type,
        "actor_id": row.actor_id,
        "timestamp": row.timestamp.isoformat() if row.timestamp else None,
        "correlation_id": row.correlation_id,
        "causation_id": row.causation_id,
        "sequence": row.sequence,
        "schema_version": row.schema_version,
    }


@router.get("/feed")
def get_execution_event_feed(
    organization_id: str = Query(...),
    limit: int = Query(_FEED_ROW_LIMIT, ge=1, le=500),
    after_timestamp: datetime | None = Query(None),
    after_id: str | None = Query(None),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Authorized, tenant-scoped event feed with reconnect/replay semantics.

    Issue #348 layer: the persisted event store (`domain_events`) is the
    authoritative source, so the feed replays from a keyset cursor
    (`after_timestamp` + `after_id`) instead of an in-memory position.
    Events are projected without metadata payloads; ordering follows the
    persisted (timestamp, id) keyset, and each row keeps its per-aggregate
    sequence. Fail-closed: non-member -> 403, incomplete cursor -> 422.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)

    if (after_timestamp is None) != (after_id is None):
        raise HTTPException(
            status_code=422,
            detail="replay requires both after_timestamp and after_id",
        )
    after_ts = after_timestamp
    if after_ts is not None and after_ts.tzinfo is None:
        after_ts = after_ts.replace(tzinfo=timezone.utc)

    with dor.database.session(context.organization_id) as session:
        query = select(EventModel).where(
            EventModel.organization_id == organization_id
        )
        if after_ts is not None and after_id is not None:
            query = query.where(
                tuple_(EventModel.timestamp, EventModel.id)
                > (after_ts, after_id)
            )
        rows = session.scalars(
            query.order_by(EventModel.timestamp, EventModel.id).limit(limit + 1)
        ).all()

    has_more = len(rows) > limit
    rows = rows[:limit]
    last = rows[-1] if rows else None
    cursor: dict[str, Any] | None = None
    if last is not None:
        cursor = {
            "timestamp": last.timestamp.isoformat() if last.timestamp else None,
            "id": last.id,
        }

    return {
        "events": [_event_feed_row(row) for row in rows],
        "event_count": len(rows),
        "limit": limit,
        "has_more": has_more,
        "cursor": cursor,
        "replay": {
            "semantics": "keyset (timestamp, id)",
            "note": (
                "reconnect by passing the returned cursor as after_timestamp "
                "and after_id; sequence stays per-aggregate"
            ),
        },
        "freshness": {"source": "domain_events", "fetched_at": now.isoformat()},
    }


@router.get("/queue")
def get_execution_queue(
    organization_id: str = Query(...),
    limit: int = Query(_QUEUE_ROW_LIMIT, ge=1, le=200),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read-only queue and worker projection for the authenticated organization.

    Issue #348 layer: the durable queue (`runtime_queue_messages`) and the
    registered worker service identities are tenant-keyed and therefore
    projectable. Worker freshness is NOT persisted anywhere; it is reported
    as a named gap instead of being derived from unrelated tables.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)

    with dor.database.session(context.organization_id) as session:
        status_counts = session.execute(
            select(QueueMessageModel.status, func.count())
            .where(QueueMessageModel.organization_id == organization_id)
            .group_by(QueueMessageModel.status)
        ).all()
        counts: dict[str, int] = {
            str(status): int(value) for status, value in status_counts
        }
        rows = session.scalars(
            select(QueueMessageModel)
            .where(QueueMessageModel.organization_id == organization_id)
            .order_by(QueueMessageModel.updated_at.desc())
            .limit(limit)
        ).all()
        identities = session.scalars(
            select(WorkerServiceIdentityModel)
            .where(WorkerServiceIdentityModel.organization_id == organization_id)
            .order_by(WorkerServiceIdentityModel.updated_at.desc())
        ).all()

    known_statuses = ("pending", "leased", "completed", "dead_letter")
    summary = {status_name: int(counts.get(status_name, 0)) for status_name in known_statuses}
    unknown = 0
    total = 0
    for key, value in counts.items():
        total += value
        if key not in known_statuses:
            unknown += value
    summary["unknown"] = unknown
    summary["total"] = total

    return {
        "summary": summary,
        "messages": [_queue_row(row, now) for row in rows],
        "message_count": len(rows),
        "limit": limit,
        "workers": [
            {
                "service_id": identity.service_id,
                "capabilities": list(identity.capabilities or []),
                "disabled": bool(identity.disabled),
                "registered_at": identity.created_at.isoformat()
                if identity.created_at
                else None,
                "updated_at": identity.updated_at.isoformat()
                if identity.updated_at
                else None,
            }
            for identity in identities
        ],
        "worker_freshness": {
            "status": "not persisted",
            "note": (
                "worker heartbeats are not persisted; worker freshness is a "
                "documented gap (issue #348)"
            ),
        },
        "freshness": {
            "source": "runtime_queue_messages + worker_service_identities",
            "fetched_at": now.isoformat(),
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
