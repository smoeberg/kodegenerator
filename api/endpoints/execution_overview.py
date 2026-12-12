"""Read-only operator overview projection for canonical execution pipelines."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, tuple_

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints.pipeline import _pipeline_context, _workflow_for_organization
from domain.agent_job import AgentJobRecord
from domain.event import EventType
from domain.task_budget import (
    CRITICAL_UTILISATION as _TASK_BUDGET_CRITICAL_UTILISATION,
    WARNING_UTILISATION as _TASK_BUDGET_WARNING_UTILISATION,
    resolve_task_budget as _resolve_task_budget,
    sum_task_usage as _sum_task_usage,
)
from infrastructure.persistence.artifact_acceptance_models import (
    ArtifactAcceptanceModel,
)
from infrastructure.persistence.factory_run_models import FactoryAgentLogModel
from infrastructure.persistence.delivery_certificate_models import (
    DeliveryCertificateModel,
)
from infrastructure.persistence.models import (
    EventModel,
    GovernedLLMCallModel,
    RoleAssignmentModel,
    RoleDefinitionModel,
    TaskExecutionModel,
)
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
_TERMINAL_FAILED_STATES = {"failed"}
_COMPLETED_TASK_STATES = {"succeeded", "success", "completed", "done"}

# Sources that cannot be joined onto a workflow id through an authoritative
# edge today. They are reported honestly instead of being guessed together.
# agent_logs left this list in migration 049: the edge is persisted at upload
# time (worker-supplied, canonical-validated) — never derived from log content.
# decisions left this list as a snapshot projection: the workflow snapshot is
# authoritative for its own gates, but the projection is current state, not an
# append-only decision chain — that distinction stays named in the section note.
_UNLINKED_SOURCES: dict[str, str] = {}

# Task budget (candidate B): budgets are declared per task in its metadata or
# fall back to one organization-wide default; the projection only sums usage
# that was actually recorded on the job ledger and never guesses the rest.
# Resolution and summation live in domain/task_budget.py (shared with the
# orchestrator's hard budget stop); thresholds are imported from there.

_QUEUE_ROW_LIMIT = 100
_MAX_LAST_ERROR_CHARS = 200
_FEED_ROW_LIMIT = 100
_AUTHORITY_ROW_LIMIT = 100
_DENIED_AUTHORIZATIONS_THRESHOLD = 5
_MAX_REASON_CHARS = 200

#: A worker is "fresh" while its last persisted heartbeat is younger than
#: this window (three queue lease intervals); older heartbeats are "stale"
#: and a worker that has never heartbeat is "unknown". Derived at read time
#: from the persisted last_seen_at - never guessed from queue leases.
_WORKER_FRESHNESS_SECONDS = 180

#: The governed LLM call projection mirrors the queue projection's row cap.
#: It is organization-keyed by design - `governed_llm_calls` has no workflow
#: column, so a workflow join would be a guess and is never attempted.
_LLM_CALL_ROW_LIMIT = 50

#: Whitelisted authority-audit metadata keys. The audit event metadata is a
#: fixed contract created by domain.authorization_audit; only these decision
#: facts are projected, never arbitrary payloads.
_AUTHORITY_METADATA_KEYS = (
    "command_id",
    "command_type",
    "capability_id",
    "resource_id",
    "resource_organization_id",
    "reason_code",
    "reason",
)

#: Derived alert thresholds (issue #348): every threshold is fixed, echoed in
#: the response, and evaluated over authoritative persisted sources only.
_ALERT_THRESHOLDS = {
    "dead_letter_messages": 0,
    "expired_leases": 0,
    "unknown_queue_statuses": 0,
    "failed_pipelines": 0,
    "denied_authorizations_24h": _DENIED_AUTHORIZATIONS_THRESHOLD,
    "task_budget_utilisation_warning": _TASK_BUDGET_WARNING_UTILISATION,
    "task_budget_utilisation_critical": _TASK_BUDGET_CRITICAL_UTILISATION,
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
    raw_tasks = snapshot.get("tasks")
    tasks = (
        [
            {
                "task_id": str(task.get("id") or ""),
                "task_type": str(task.get("task_type") or ""),
                "status": str(task.get("status") or ""),
                "dod": task.get("dod")
                if isinstance(task.get("dod"), Mapping)
                else None,
            }
            for task in raw_tasks
            if isinstance(task, Mapping)
        ]
        if isinstance(raw_tasks, list)
        else []
    )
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
        "tasks": tasks,
    }


def _utc(value: datetime | None) -> datetime | None:
    """Normalize a naive timestamp to UTC; None passes through."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _correlation_decision_rows(orchestrator: PipelineOrchestrator, workflow: Any) -> list[dict[str, Any]]:
    """Project the workflow's gate decisions from its authoritative snapshot.

    A read-only projection of current decision state, resolved by the
    orchestrator's own active-round logic — never a duplicated resolver.
    This is not an append-only decision chain: regular records carry no
    timestamp (only baseline approvals do), so ``decided_at`` is honestly
    null there and pending gates read ``pending`` — never guessed.
    """
    history = workflow.context.get("gate_decision_history", []) or []
    latest_by_gate: dict[str, Mapping[str, Any]] = {}
    if isinstance(history, list):
        for record in history:
            if isinstance(record, Mapping) and record.get("gate_id") is not None:
                latest_by_gate[str(record["gate_id"])] = record
    rows: list[dict[str, Any]] = []
    for gate in getattr(workflow, "gates", None) or []:
        gate_id = str(gate.id)
        record = latest_by_gate.get(gate_id)
        try:
            decision = orchestrator.get_gate_decision(str(workflow.id), gate_id)
        except (ValueError, KeyError):
            decision = None
        rows.append(
            {
                "gate_id": gate_id,
                "gate_name": str(gate.name or "—"),
                "decision": decision or "pending",
                "approver": str(record["approver"]) if record and record.get("approver") else None,
                "round": record.get("round") if record and isinstance(record.get("round"), int) else None,
                "decided_at": str(record["approved_at"]) if record and record.get("approved_at") else None,
            }
        )
    return rows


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
        queue_rows = session.scalars(
            select(QueueMessageModel)
            .where(
                QueueMessageModel.organization_id == organization_id,
                QueueMessageModel.workflow_id == workflow_id,
            )
            .order_by(QueueMessageModel.updated_at.desc())
            .limit(_QUEUE_ROW_LIMIT)
        ).all()
        receipt_rows = session.scalars(
            select(TaskExecutionModel)
            .where(
                TaskExecutionModel.organization_id == organization_id,
                TaskExecutionModel.workflow_id == workflow_id,
            )
            .order_by(TaskExecutionModel.updated_at.desc())
            .limit(_QUEUE_ROW_LIMIT)
        ).all()
        acceptance_rows = session.scalars(
            select(ArtifactAcceptanceModel)
            .where(
                ArtifactAcceptanceModel.organization_id == organization_id,
                ArtifactAcceptanceModel.workflow_id == workflow_id,
            )
            .order_by(ArtifactAcceptanceModel.accepted_at.desc())
            .limit(_QUEUE_ROW_LIMIT)
        ).all()
        certificate_rows = session.scalars(
            select(DeliveryCertificateModel)
            .where(
                DeliveryCertificateModel.organization_id == organization_id,
                DeliveryCertificateModel.workflow_id == workflow_id,
            )
            .order_by(DeliveryCertificateModel.certified_at.desc())
            .limit(_QUEUE_ROW_LIMIT)
        ).all()
        agent_log_rows = session.scalars(
            select(FactoryAgentLogModel)
            .where(
                FactoryAgentLogModel.organization_id == organization_id,
                FactoryAgentLogModel.workflow_id == workflow_id,
            )
            .order_by(FactoryAgentLogModel.created_at.desc())
            .limit(_QUEUE_ROW_LIMIT)
        ).all()

    events = [_correlation_event_row(event) for event in recorded]
    truncated = len(events) > limit
    events = events[:limit]
    now = datetime.now(timezone.utc)

    job_records = [
        record
        for record in orchestrator.list_job_records(workflow_id)
        if record.organization_id in (None, organization_id)
    ]
    job_records.sort(key=lambda record: record.created_at, reverse=True)
    task_metadata = {
        task.id: dict(task.metadata or {})
        for task in orchestrator.list_tasks(workflow_id)
    }

    return {
        "workflow": workflow_block,
        "decisions": {
            "gates": _correlation_decision_rows(orchestrator, workflow),
            "gate_count": len(getattr(workflow, "gates", None) or []),
            "note": (
                "gate decisions are projected from the authoritative workflow "
                "snapshot (resolved by the orchestrator's active-round logic); "
                "this is current state, not an append-only decision chain, and "
                "regular decisions carry no timestamp — decided_at stays null "
                "there, never guessed"
            ),
        },
        "events": events,
        "event_count": len(events),
        "total_recorded_events": len(recorded),
        "truncated": truncated,
        "limit": limit,
        "queue": {
            "messages": [_queue_row(row, now) for row in queue_rows],
            "message_count": len(queue_rows),
            "note": (
                "only messages enqueued with a persisted workflow_id edge appear "
                "here; organization-keyed messages remain in the queue projection"
            ),
        },
        "receipts": {
            "executions": [_receipt_row(row) for row in receipt_rows],
            "receipt_count": len(receipt_rows),
            "note": (
                "only execution receipts recorded with a persisted workflow_id "
                "edge appear here; edgeless receipts remain organization-keyed"
            ),
        },
        "artifacts": {
            "acceptances": [_acceptance_row(row) for row in acceptance_rows],
            "acceptance_count": len(acceptance_rows),
            "note": (
                "only artifact acceptances recorded with a persisted workflow_id "
                "edge appear here; edgeless acceptances remain organization-keyed"
            ),
        },
        "certificates": {
            "certificates": [_certificate_row(row) for row in certificate_rows],
            "certificate_count": len(certificate_rows),
            "note": (
                "only delivery certificates recorded with a persisted workflow_id "
                "edge appear here; edgeless certificates remain organization-keyed"
            ),
        },
        "agent_logs": {
            "logs": [_agent_log_row(row) for row in agent_log_rows],
            "log_count": len(agent_log_rows),
            "note": (
                "only agent logs uploaded with a persisted workflow_id edge appear "
                "here (edge set by the authenticated worker at upload time, "
                "migration 049); content-addressed entries without an edge remain "
                "organization-keyed and resolvable by digest. The projection carries "
                "fixed keys only — never the log content itself"
            ),
        },
        "jobs": {
            "jobs": [_job_row(record) for record in job_records],
            "job_count": len(job_records),
            "task_budgets": _task_budget_rows(job_records, task_metadata),
            "note": (
                "agent job records come from the pipeline runtime snapshot ledger, "
                "keyed by workflow_id at write time; records are org-filtered and "
                "usage, provenance and prompts are never projected. Task budgets "
                "are declared in task metadata or one organization-wide default; "
                "an undeclared budget and an unknown spent sum are reported as "
                "such, never green"
            ),
        },
        "unlinked": {name: reason for name, reason in _UNLINKED_SOURCES.items()},
        "freshness": {
            "source": (
                "pipeline runtime snapshot + event store + runtime_queue_messages "
                "+ task_executions + artifact_acceptances + delivery_certificates "
                "+ factory_agent_logs + pipeline agent job records (task budgets "
                "derived from the same ledger)"
            ),
            "fetched_at": now.isoformat(),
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
        "workflow_id": row.workflow_id,
        "lease_until": row.lease_until.isoformat() if row.lease_until else None,
        "lease_state": lease_state,
        "last_error": last_error[:_MAX_LAST_ERROR_CHARS] or None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _llm_call_row(row: GovernedLLMCallModel, now: datetime) -> dict[str, Any]:
    """Project one governed LLM call without its value or provenance.

    Redaction principle: `value`, `provenance` and the `fencing_token`
    (a lease secret) are never exposed. `lease_state` is derived at read
    time from the persisted `lease_expires_at` - completed calls are
    closed, in-progress calls are fresh while their lease holds and stale
    once it expires.
    """
    lease_expires_at = row.lease_expires_at
    if lease_expires_at is not None and lease_expires_at.tzinfo is None:
        lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
    if row.status == "completed":
        lease_state = "closed"
    elif lease_expires_at is not None and lease_expires_at > now:
        lease_state = "fresh"
    else:
        lease_state = "stale"
    return {
        "idempotency_key": row.idempotency_key,
        "prompt_fingerprint": row.prompt_fingerprint,
        "status": row.status,
        "failure_class": row.failure_class,
        "lease_expires_at": row.lease_expires_at.isoformat()
        if row.lease_expires_at
        else None,
        "lease_state": lease_state,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _worker_freshness_row(
    identity: WorkerServiceIdentityModel, now: datetime
) -> str:
    """Derive one worker's freshness from its persisted heartbeat, fail-closed."""
    last_seen = identity.last_seen_at
    if last_seen is None:
        return "unknown"
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    if (now - last_seen).total_seconds() <= _WORKER_FRESHNESS_SECONDS:
        return "fresh"
    return "stale"


def _receipt_row(row: TaskExecutionModel) -> dict[str, Any]:
    """Project one execution receipt without its payload or result content."""
    return {
        "execution_id": row.execution_id,
        "task_type": row.task_type,
        "capability_id": row.capability_id,
        "status": row.status,
        "actor_id": row.actor_id,
        "error_code": row.error_code,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _acceptance_row(row: ArtifactAcceptanceModel) -> dict[str, Any]:
    """Project one acceptance without its specs or acceptance payloads."""
    return {
        "acceptance_id": row.acceptance_id,
        "repository": row.repository,
        "bundle_fingerprint": row.bundle_fingerprint,
        "contract_id": row.contract_id,
        "contract_version": row.contract_version,
        "accepted_by": row.accepted_by,
        "accepted_at": row.accepted_at.isoformat() if row.accepted_at else None,
    }


def _agent_log_row(row: FactoryAgentLogModel) -> dict[str, Any]:
    """Project one agent log entry by its persisted edge — never its content."""
    return {
        "reference": f"sha256:{row.digest}",
        "size": row.size,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _certificate_row(row: DeliveryCertificateModel) -> dict[str, Any]:
    """Project one certificate without its candidate or certificate payloads."""
    return {
        "certificate_id": row.certificate_id,
        "candidate_id": row.candidate_id,
        "result": row.result,
        "contract_id": row.contract_id,
        "contract_version": row.contract_version,
        "certified_by": row.certified_by,
        "certified_at": row.certified_at.isoformat() if row.certified_at else None,
    }


def _job_row(record: AgentJobRecord) -> dict[str, Any]:
    """Project one agent job record without usage, provenance or prompts."""
    agent = record.agent
    return {
        "job_id": record.job_id,
        "task_id": record.task_id,
        "task_type": record.task_type,
        "role": record.role,
        "attempt": record.attempt,
        "status": record.status.value,
        "agent": {
            "tool": agent.tool,
            "worker_id": agent.worker_id,
            "provider": agent.provider,
            "model": agent.model,
            "brand": agent.brand,
        },
        "stack": record.stack,
        "prompt_version": record.prompt_version,
        "rule_version": record.rule_version,
        "work_package_id": record.work_package_id,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "finished_at": (
            record.finished_at.isoformat() if record.finished_at else None
        ),
        "duration_seconds": record.duration_seconds,
        "error": record.error,
    }


def _task_budget(
    metadata: Mapping[str, Any] | None,
) -> tuple[int | None, str]:
    """Delegate to the shared budget core so projections cannot drift."""
    budget = _resolve_task_budget(metadata)
    return budget.budget_total_tokens, budget.source


def _task_budget_row(
    task_id: str,
    task_type: str | None,
    budget: int | None,
    budget_source: str,
    jobs: list[AgentJobRecord],
    *,
    stopped: bool = False,
) -> dict[str, Any]:
    """Project one task's budget from the shared core; never guess the rest.

    Queued attempts have not run, so their absent usage is not unknown data.
    A started attempt without recorded usage makes the spent sum unknown and
    the escalation 'unknown' — fail-closed, never green. ``stopped`` records
    an authoritative hard budget stop made by the orchestrator.
    """
    usage = _sum_task_usage(jobs)
    spent_tokens = usage.spent_total_tokens
    spent_seconds = usage.spent_duration_seconds
    spent_cost = usage.spent_cost_usd
    if budget is None:
        escalation, utilisation = "undeclared", None
    elif spent_tokens is None:
        escalation, utilisation = "unknown", None
    else:
        utilisation = round(spent_tokens / budget, 3)
        if utilisation >= _TASK_BUDGET_CRITICAL_UTILISATION:
            escalation = "critical"
        elif utilisation >= _TASK_BUDGET_WARNING_UTILISATION:
            escalation = "warning"
        else:
            escalation = "none"
    return {
        "task_id": task_id,
        "task_type": task_type,
        "attempt_count": len(jobs),
        "budget_total_tokens": budget,
        "budget_source": budget_source,
        "spent_total_tokens": spent_tokens,
        "spent_duration_seconds": spent_seconds,
        "spent_cost_usd": spent_cost,
        "utilisation": utilisation,
        "escalation": escalation,
        "warning_threshold": _TASK_BUDGET_WARNING_UTILISATION,
        "critical_threshold": _TASK_BUDGET_CRITICAL_UTILISATION,
        "stopped": stopped,
    }


def _task_budget_rows(
    jobs: list[AgentJobRecord],
    task_metadata: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Derive one budget row per task from the authoritative job ledger."""
    by_task: dict[str, list[AgentJobRecord]] = defaultdict(list)
    for job in jobs:
        by_task[job.task_id].append(job)
    rows: list[dict[str, Any]] = []
    for task_id, task_jobs in by_task.items():
        metadata = task_metadata.get(task_id) or {}
        budget, source = _task_budget(metadata)
        task_type = next(
            (
                str(job.task_type)
                for job in task_jobs
                if job.task_type
            ),
            None,
        )
        rows.append(
            _task_budget_row(
                task_id,
                task_type,
                budget,
                source,
                task_jobs,
                stopped=bool(metadata.get("budget_exhausted")),
            )
        )
    rows.sort(key=lambda row: str(row["task_id"]))
    return rows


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
    event_type: str | None = Query(None, min_length=1, max_length=128),
    actor_id: str | None = Query(None, min_length=1, max_length=128),
    aggregate_id: str | None = Query(None, min_length=1, max_length=128),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Authorized, tenant-scoped event feed with reconnect/replay semantics.

    Issue #348 layer: the persisted event store (`domain_events`) is the
    authoritative source, so the feed replays from a keyset cursor
    (`after_timestamp` + `after_id`) instead of an in-memory position.
    Optional audit-search filters (event_type, actor_id, aggregate_id and a
    since/until window) narrow the same persisted rows — they never widen
    the tenant scope. Events are projected without metadata payloads;
    ordering follows the persisted (timestamp, id) keyset, and each row
    keeps its per-aggregate sequence. Fail-closed: non-member -> 403,
    incomplete cursor -> 422, unknown event_type -> 422, since > until -> 422.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)
    if (after_timestamp is None) != (after_id is None):
        raise HTTPException(
            status_code=422,
            detail="replay requires both after_timestamp and after_id",
        )
    after_ts = _utc(after_timestamp)

    filters: dict[str, Any] = {}
    if event_type is not None:
        if event_type not in EventType.__members__:
            raise HTTPException(
                status_code=422,
                detail="event_type must be a known EventType name",
            )
        filters["event_type"] = event_type
    if actor_id is not None:
        filters["actor_id"] = actor_id
    if aggregate_id is not None:
        filters["aggregate_id"] = aggregate_id
    since_ts = _utc(since)
    until_ts = _utc(until)
    if since_ts is not None:
        filters["since"] = since_ts.isoformat()
    if until_ts is not None:
        filters["until"] = until_ts.isoformat()
    if since_ts is not None and until_ts is not None and since_ts > until_ts:
        raise HTTPException(
            status_code=422,
            detail="since must not be after until",
        )

    with dor.database.session(context.organization_id) as session:
        query = select(EventModel).where(
            EventModel.organization_id == organization_id
        )
        if after_ts is not None and after_id is not None:
            query = query.where(
                tuple_(EventModel.timestamp, EventModel.id)
                > (after_ts, after_id)
            )
        if event_type is not None:
            query = query.where(EventModel.event_type == event_type)
        if actor_id is not None:
            query = query.where(EventModel.actor_id == actor_id)
        if aggregate_id is not None:
            query = query.where(EventModel.aggregate_id == aggregate_id)
        if since_ts is not None:
            query = query.where(EventModel.timestamp >= since_ts)
        if until_ts is not None:
            query = query.where(EventModel.timestamp <= until_ts)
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
        "filters": filters,
        "replay": {
            "semantics": "keyset (timestamp, id)",
            "note": (
                "reconnect by passing the returned cursor as after_timestamp "
                "and after_id; sequence stays per-aggregate"
            ),
        },
        "freshness": {"source": "domain_events", "fetched_at": now.isoformat()},
    }


def _authority_decision_row(row: EventModel) -> dict[str, Any]:
    """Project one persisted authorization decision from its audit contract."""
    metadata = dict(row.event_metadata or {})
    reason = str(metadata.get("reason") or "").strip()
    return {
        "event_id": row.id,
        "decision": "granted"
        if row.event_type == "AUTHORIZATION_GRANTED"
        else "denied",
        "timestamp": row.timestamp.isoformat() if row.timestamp else None,
        "actor_id": row.actor_id,
        "aggregate_id": row.aggregate_id,
        "aggregate_type": row.aggregate_type,
        "correlation_id": row.correlation_id,
        **{
            key: metadata.get(key) for key in _AUTHORITY_METADATA_KEYS
        },
        "reason": reason[:_MAX_REASON_CHARS] or None,
    }


@router.get("/authority")
def get_execution_authority(
    organization_id: str = Query(...),
    decision: str | None = Query(None),
    limit: int = Query(_AUTHORITY_ROW_LIMIT, ge=1, le=200),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read-only authority grants and denials for the authenticated organization.

    Issue #348 layer: authorization decisions are already persisted as
    immutable domain events (`AUTHORIZATION_GRANTED`/`AUTHORIZATION_DENIED`)
    and effective grants as role assignments joined with their role
    definitions. This endpoint projects both without adding a source.
    `decision` filters to `granted` or `denied`; anything else is rejected.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)
    decision_filter: list[str]
    if decision is None:
        decision_filter = ["AUTHORIZATION_GRANTED", "AUTHORIZATION_DENIED"]
    elif decision == "granted":
        decision_filter = ["AUTHORIZATION_GRANTED"]
    elif decision == "denied":
        decision_filter = ["AUTHORIZATION_DENIED"]
    else:
        raise HTTPException(
            status_code=422,
            detail="decision must be 'granted' or 'denied'",
        )

    with dor.database.session(context.organization_id) as session:
        rows = session.scalars(
            select(EventModel)
            .where(
                EventModel.organization_id == organization_id,
                EventModel.event_type.in_(decision_filter),
            )
            .order_by(EventModel.timestamp.desc(), EventModel.id.desc())
            .limit(limit)
        ).all()
        granted = session.scalar(
            select(func.count())
            .select_from(EventModel)
            .where(
                EventModel.organization_id == organization_id,
                EventModel.event_type == "AUTHORIZATION_GRANTED",
            )
        )
        denied = session.scalar(
            select(func.count())
            .select_from(EventModel)
            .where(
                EventModel.organization_id == organization_id,
                EventModel.event_type == "AUTHORIZATION_DENIED",
            )
        )
        assignment_rows = session.execute(
            select(RoleAssignmentModel, RoleDefinitionModel)
            .join(
                RoleDefinitionModel,
                (RoleAssignmentModel.organization_id == RoleDefinitionModel.organization_id)
                & (RoleAssignmentModel.role_definition_id == RoleDefinitionModel.id),
            )
            .where(
                RoleAssignmentModel.organization_id == organization_id,
                RoleAssignmentModel.status == "active",
                RoleDefinitionModel.status == "active",
            )
            .order_by(RoleAssignmentModel.actor_id, RoleAssignmentModel.role_definition_id)
        ).all()

    return {
        "summary": {
            "granted": int(granted or 0),
            "denied": int(denied or 0),
        },
        "decisions": [_authority_decision_row(row) for row in rows],
        "decision_count": len(rows),
        "limit": limit,
        "grants": [
            {
                "actor_id": assignment.actor_id,
                "role_definition_id": assignment.role_definition_id,
                "role_name": definition.name,
                "capabilities": list(definition.capabilities or []),
                "assigned_at": assignment.created_at.isoformat()
                if assignment.created_at
                else None,
            }
            for assignment, definition in assignment_rows
        ],
        "grant_count": len(assignment_rows),
        "freshness": {
            "source": "domain_events (authorization audit) + role_assignments + role_definitions",
            "fetched_at": now.isoformat(),
        },
    }




@router.get("/alerts")
def get_execution_alerts(
    organization_id: str = Query(...),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Derived threshold alerts over authoritative, tenant-scoped sources.

    Issue #348 layer: alerts are derived metrics, kept separate from the
    facts they read (queue projection, pipeline snapshots, authorization
    audit events). Every threshold is fixed and echoed in the response; a
    threshold breach is never hidden, and an unreadable source is reported
    as unknown instead of green.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)
    alerts: list[dict[str, Any]] = []

    with dor.database.session(context.organization_id) as session:
        status_counts = session.execute(
            select(QueueMessageModel.status, func.count())
            .where(QueueMessageModel.organization_id == organization_id)
            .group_by(QueueMessageModel.status)
        ).all()
        counts = {str(status): int(value) for status, value in status_counts}
        expired_leases = session.scalar(
            select(func.count())
            .select_from(QueueMessageModel)
            .where(
                QueueMessageModel.organization_id == organization_id,
                QueueMessageModel.status == "leased",
                QueueMessageModel.lease_until.is_not(None),
                QueueMessageModel.lease_until < now,
            )
        )
        denied_24h = session.scalar(
            select(func.count())
            .select_from(EventModel)
            .where(
                EventModel.organization_id == organization_id,
                EventModel.event_type == "AUTHORIZATION_DENIED",
                EventModel.timestamp >= now - timedelta(hours=24),
            )
        )

    known_statuses = ("pending", "leased", "completed", "dead_letter")
    dead_letter = int(counts.get("dead_letter", 0))
    unknown_statuses = sum(
        value for key, value in counts.items() if key not in known_statuses
    )
    if dead_letter > _ALERT_THRESHOLDS["dead_letter_messages"]:
        alerts.append(
            {
                "component": "queue",
                "severity": "critical",
                "observed": dead_letter,
                "threshold": _ALERT_THRESHOLDS["dead_letter_messages"],
                "detail": "dead-letter messages require operator attention",
            }
        )
    expired = int(expired_leases or 0)
    if expired > _ALERT_THRESHOLDS["expired_leases"]:
        alerts.append(
            {
                "component": "queue",
                "severity": "warning",
                "observed": expired,
                "threshold": _ALERT_THRESHOLDS["expired_leases"],
                "detail": "leased messages have expired leases",
            }
        )
    if unknown_statuses > _ALERT_THRESHOLDS["unknown_queue_statuses"]:
        alerts.append(
            {
                "component": "queue",
                "severity": "warning",
                "observed": unknown_statuses,
                "threshold": _ALERT_THRESHOLDS["unknown_queue_statuses"],
                "detail": "queue messages carry unknown statuses",
            }
        )

    orchestrator = get_pipeline_registry(
        dor, organization_id=organization_id
    ).orchestrator
    orchestrator._restore()
    failed_pipelines = 0
    for workflow in orchestrator._workflows.values():
        if _workflow_organization_id(workflow) != organization_id:
            continue
        snapshot = orchestrator.get_pipeline_status(workflow.id)
        if (
            str(snapshot.get("current_state") or "").strip().lower()
            in _TERMINAL_FAILED_STATES
        ):
            failed_pipelines += 1
        task_metadata = {
            task.id: dict(task.metadata or {})
            for task in orchestrator.list_tasks(workflow.id)
        }
        for budget_row in _task_budget_rows(
            list(orchestrator.list_job_records(workflow.id)), task_metadata
        ):
            if budget_row["escalation"] == "none":
                continue
            observed = budget_row["utilisation"]
            if budget_row["escalation"] == "critical":
                severity = "critical"
                threshold = _ALERT_THRESHOLDS["task_budget_utilisation_critical"]
            else:
                severity = "warning"
                threshold = _ALERT_THRESHOLDS["task_budget_utilisation_warning"]
            if budget_row["escalation"] == "unknown":
                detail = (
                    f"task {budget_row['task_id']} in pipeline {workflow.id} has "
                    "a declared budget but incomplete usage records"
                )
                observed = None
            else:
                detail = (
                    f"task {budget_row['task_id']} in pipeline {workflow.id} has "
                    f"used {budget_row['spent_total_tokens']} of "
                    f"{budget_row['budget_total_tokens']} budgeted tokens"
                )
            alerts.append(
                {
                    "component": "task_budget",
                    "severity": severity,
                    "observed": observed,
                    "threshold": threshold,
                    "detail": detail,
                }
            )
    if failed_pipelines > _ALERT_THRESHOLDS["failed_pipelines"]:
        alerts.append(
            {
                "component": "pipelines",
                "severity": "critical",
                "observed": failed_pipelines,
                "threshold": _ALERT_THRESHOLDS["failed_pipelines"],
                "detail": "pipelines are in the failed state",
            }
        )

    denied = int(denied_24h or 0)
    if denied >= _ALERT_THRESHOLDS["denied_authorizations_24h"]:
        alerts.append(
            {
                "component": "authority",
                "severity": "warning",
                "observed": denied,
                "threshold": _ALERT_THRESHOLDS["denied_authorizations_24h"],
                "detail": "authorization denials within the last 24 hours",
            }
        )

    return {
        "alerts": alerts,
        "alert_count": len(alerts),
        "thresholds": dict(_ALERT_THRESHOLDS),
        "freshness": {
            "source": (
                "runtime_queue_messages + pipeline runtime snapshot "
                "+ domain_events (authorization audit) + pipeline agent job "
                "records (task budgets derived from the same ledger)"
            ),
            "fetched_at": now.isoformat(),
        },
    }




@router.get("/queue")
def get_execution_queue(
    organization_id: str = Query(...),
    workflow_id: str | None = Query(None),
    limit: int = Query(_QUEUE_ROW_LIMIT, ge=1, le=200),
    dor: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read-only queue and worker projection for the authenticated organization.

    Issue #348 layer: the durable queue (`runtime_queue_messages`) and the
    registered worker service identities are tenant-keyed and therefore
    projectable. An optional `workflow_id` filters to messages carrying the
    persisted authoritative edge recorded at enqueue time. Worker freshness
    is NOT persisted anywhere; it is reported as a named gap instead of being
    derived from unrelated tables. The governed LLM call projection is
    organization-keyed by design (no workflow column exists) and redacts
    value, provenance and the fencing token.
    """
    context = _pipeline_context(dor, current_user, organization_id)
    now = datetime.now(timezone.utc)

    with dor.database.session(context.organization_id) as session:
        scope = [QueueMessageModel.organization_id == organization_id]
        if workflow_id is not None:
            scope.append(QueueMessageModel.workflow_id == workflow_id)
        status_counts = session.execute(
            select(QueueMessageModel.status, func.count())
            .where(*scope)
            .group_by(QueueMessageModel.status)
        ).all()
        counts: dict[str, int] = {
            str(status): int(value) for status, value in status_counts
        }
        rows = session.scalars(
            select(QueueMessageModel)
            .where(*scope)
            .order_by(QueueMessageModel.updated_at.desc())
            .limit(limit)
        ).all()
        identities = session.scalars(
            select(WorkerServiceIdentityModel)
            .where(WorkerServiceIdentityModel.organization_id == organization_id)
            .order_by(WorkerServiceIdentityModel.updated_at.desc())
        ).all()
        llm_calls = session.scalars(
            select(GovernedLLMCallModel)
            .where(GovernedLLMCallModel.organization_id == organization_id)
            .order_by(GovernedLLMCallModel.updated_at.desc())
            .limit(_LLM_CALL_ROW_LIMIT)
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
        # Echo the applied workflow filter so readers can see which edge the
        # rows are scoped to; null means the whole organization's queue.
        "workflow_id": workflow_id,
        "messages": [_queue_row(row, now) for row in rows],
        "message_count": len(rows),
        "limit": limit,
        "workers": [
            {
                "service_id": identity.service_id,
                "capabilities": list(identity.capabilities or []),
                "disabled": bool(identity.disabled),
                "instance_id": identity.last_instance_id,
                "last_seen_at": identity.last_seen_at.isoformat()
                if identity.last_seen_at
                else None,
                "freshness": _worker_freshness_row(identity, now),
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
            "status": "derived",
            "threshold_seconds": _WORKER_FRESHNESS_SECONDS,
            "fresh": sum(
                1
                for identity in identities
                if _worker_freshness_row(identity, now) == "fresh"
            ),
            "stale": sum(
                1
                for identity in identities
                if _worker_freshness_row(identity, now) == "stale"
            ),
            "unknown": sum(
                1
                for identity in identities
                if _worker_freshness_row(identity, now) == "unknown"
            ),
            "note": (
                "derived from persisted heartbeats (worker_service_identities."
                "last_seen_at, migration 046); a worker is fresh within "
                f"{_WORKER_FRESHNESS_SECONDS}s, stale beyond it and unknown "
                "before its first heartbeat"
            ),
        },
        "llm_calls": [_llm_call_row(row, now) for row in llm_calls],
        "llm_call_count": len(llm_calls),
        "llm_call_note": (
            "current governed LLM replay state, organization-keyed by design "
            "(the governed_llm_calls table has no workflow column, so a "
            "workflow join is never guessed); value, provenance and fencing "
            "token are never exposed and lease_state is derived at read time "
            "from the persisted lease_expires_at"
        ),
        "freshness": {
            "source": (
                "runtime_queue_messages + worker_service_identities "
                "+ governed_llm_calls"
            ),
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
