"""Read-only DOR Command Center built on canonical authenticated API projections.

The first slice shows only data with an authoritative source: API liveness/readiness
and the active organization's pipeline execution summaries. Demo OperationsMetrics
fixtures are deliberately not presented as live telemetry.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Mapping

import streamlit as st

from dashboard.api_client import DORAPIClient, DORAPIError

_TERMINAL_STATES = {"released", "failed", "cancelled"}
_ATTENTION_ACTIONS = {"human_decision", "rejected"}

#: The factory operations section reads only authoritative, tenant-scoped
#: endpoints and caps how many milestones it inspects per refresh.
FACTORY_MILESTONE_LIMIT = 10
FACTORY_ROW_LIMIT = 100
INCIDENT_STATUSES = ("open", "acknowledged", "resolved")
REPAIR_STATUSES = ("open", "verified", "rejected", "escalated")

#: The evidence-chain section reads the redacted correlation projection and
#: mirrors the endpoint's default page size.
CORRELATION_EVENT_LIMIT = 200

#: The queue section mirrors the queue projection's row cap.
QUEUE_ROW_LIMIT = 50

#: The event feed reads the authorized tenant-scoped feed projection and
#: mirrors its default page size.
EVENT_FEED_LIMIT = 100

#: The authority section mirrors the authority projection's row cap.
AUTHORITY_ROW_LIMIT = 50


def execution_state_options(executions: Any) -> list[str]:
    """Distinct states present among the executions, sorted for stability."""
    if not isinstance(executions, list):
        return []
    return sorted(
        {
            str(row.get("current_state"))
            for row in executions
            if isinstance(row, Mapping) and row.get("current_state")
        }
    )


def filter_executions(executions: Any, state: Any = None) -> list[Mapping[str, Any]]:
    """Keep executions matching the selected state; 'alle' keeps every row."""
    if not isinstance(executions, list):
        return []
    rows = [row for row in executions if isinstance(row, Mapping)]
    if state is None or state == "" or state == "alle":
        return rows
    return [row for row in rows if row.get("current_state") == state]


def summarize_executions(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Derive deterministic headline counts from canonical execution summaries."""
    valid = [row for row in rows if isinstance(row, Mapping)]
    states = Counter(
        str(row.get("current_state") or "unknown").strip().lower()
        for row in valid
    )
    actions = Counter(
        str(row.get("action_required") or "none").strip().lower()
        for row in valid
    )
    return {
        "workflows": len(valid),
        "active": sum(
            1
            for row in valid
            if str(row.get("current_state") or "unknown").strip().lower()
            not in _TERMINAL_STATES
        ),
        "attention": sum(actions[action] for action in _ATTENTION_ACTIONS),
        "failed": states["failed"],
        "open_tasks": sum(_nonnegative_int(row.get("task_open")) for row in valid),
    }


def _nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _status_counts(
    rows: list[dict[str, Any]], statuses: tuple[str, ...]
) -> dict[str, int]:
    """Deterministic status counts; unknown values never inflate a known one."""
    counts = {status: 0 for status in statuses}
    unknown = 0
    for row in rows:
        if not isinstance(row, Mapping):
            unknown += 1
            continue
        status = str(row.get("status") or "unknown").strip().lower()
        if status in counts:
            counts[status] += 1
        else:
            unknown += 1
    return {**counts, "unknown": unknown}


def summarize_factory_ops(
    incidents: list[dict[str, Any]], assignments: list[dict[str, Any]]
) -> dict[str, int]:
    """Derive deterministic headline counts for the factory ops section."""
    incident_counts = _status_counts(incidents, INCIDENT_STATUSES)
    assignment_counts = _status_counts(assignments, REPAIR_STATUSES)
    verified = [
        row
        for row in assignments
        if isinstance(row, Mapping)
        and row.get("status") == "verified"
        and row.get("evidence_receipt_id")
    ]
    return {
        "incidents": len(incidents),
        **{f"incidents_{status}": incident_counts[status] for status in INCIDENT_STATUSES},
        "incidents_unknown": incident_counts["unknown"],
        "assignments": len(assignments),
        **{
            f"assignments_{status}": assignment_counts[status]
            for status in REPAIR_STATUSES
        },
        "assignments_unknown": assignment_counts["unknown"],
        "verified_with_evidence": len(verified),
    }


def _display(value: Any) -> str:
    text = str(value or "").strip()
    return text or "—"


def factory_incident_rows(
    incidents: list[dict[str, Any]], *, limit: int = 25
) -> list[dict[str, str]]:
    """Display rows for incidents, newest first, every cell explicit."""
    valid = [
        row
        for row in incidents
        if isinstance(row, Mapping) and row.get("registered_at")
    ]
    valid.sort(key=lambda row: str(row.get("registered_at")), reverse=True)
    return [
        {
            "Incident": _display(row.get("incident_id"))[:16],
            "Milepæl": _display(row.get("milestone_id")),
            "Stadie": _display(row.get("stage")),
            "Status": _display(row.get("status")),
            "Resume": _display(row.get("summary")),
            "Registreret": _display(row.get("registered_at")),
        }
        for row in valid[: max(0, limit)]
    ]


def factory_assignment_rows(
    assignments: list[dict[str, Any]], *, limit: int = 25
) -> list[dict[str, str]]:
    """Display rows for repair assignments, newest first."""
    valid = [
        row
        for row in assignments
        if isinstance(row, Mapping) and row.get("created_at")
    ]
    valid.sort(key=lambda row: str(row.get("created_at")), reverse=True)
    return [
        {
            "Opdrag": _display(row.get("assignment_id"))[:16],
            "Milepæl": _display(row.get("milestone_id")),
            "Stadie": _display(row.get("stage")),
            "Status": _display(row.get("status")),
            "Reparatør": _display(row.get("repair_producer")),
            "Verificerer": _display(row.get("verifier_producer")),
            "Evidens": _display(row.get("evidence_receipt_id")),
            "Oprettet": _display(row.get("created_at")),
        }
        for row in valid[: max(0, limit)]
    ]


def fetch_factory_ops(
    client: DORAPIClient, organization_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Read incidents and repair assignments for the org's recent milestones.

    Read-only and tenant-scoped by construction: every path is under the
    organization's own factory scope. A milestone whose data cannot be
    read is reported as an error and skipped - its absence must be
    visible, never rendered as green.
    """
    base = f"/api/v1/factory/organizations/{organization_id}"
    errors: list[str] = []
    milestones: list[dict[str, Any]] = []
    try:
        payload = client.get(f"{base}/milestones")
        listed = payload.get("milestones") if isinstance(payload, Mapping) else None
        if isinstance(listed, list):
            milestones = [dict(row) for row in listed if isinstance(row, Mapping)]
        else:
            errors.append("Milepælslisten returnerede et ugyldigt format.")
    except DORAPIError as exc:
        errors.append(f"Milepælslisten kunne ikke hentes (HTTP {exc.status_code}).")
    except Exception:
        errors.append("Milepælslisten kunne ikke hentes.")

    milestones.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    incidents: list[dict[str, Any]] = []
    assignments: list[dict[str, Any]] = []
    for milestone in milestones[:FACTORY_MILESTONE_LIMIT]:
        milestone_id = str(milestone.get("milestone_id") or "").strip()
        if not milestone_id:
            continue
        for path, bucket, label in (
            (
                f"{base}/milestones/{milestone_id}/incidents",
                incidents,
                "incidenter",
            ),
            (
                f"{base}/milestones/{milestone_id}/repair-assignments",
                assignments,
                "reparationsopdrag",
            ),
        ):
            try:
                payload = client.get(path, params={"limit": FACTORY_ROW_LIMIT})
                key = "incidents" if bucket is incidents else "repair_assignments"
                listed = (
                    payload.get(key) if isinstance(payload, Mapping) else None
                )
                if isinstance(listed, list):
                    bucket.extend(
                        dict(row) for row in listed if isinstance(row, Mapping)
                    )
                else:
                    errors.append(
                        f"{label} for {milestone_id} returnerede et ugyldigt format."
                    )
            except DORAPIError as exc:
                errors.append(
                    f"{label} for {milestone_id} kunne ikke hentes "
                    f"(HTTP {exc.status_code})."
                )
            except Exception:
                errors.append(f"{label} for {milestone_id} kunne ikke hentes.")
    return incidents, assignments, errors


def _mapping(payload: Any) -> Mapping[str, Any] | None:
    return payload if isinstance(payload, Mapping) else None


# --------------------------------------------------------------------- #
# Evidence chain (issue #348): the redacted correlation projection in the GUI
# --------------------------------------------------------------------- #


def fetch_correlation(
    client: DORAPIClient, organization_id: str, workflow_id: str
) -> dict[str, Any]:
    """Fetch the tenant-scoped correlation projection for one workflow."""
    payload = client.get(
        f"/api/v1/execution/{workflow_id}/correlation",
        params={"organization_id": organization_id, "limit": CORRELATION_EVENT_LIMIT},
    )
    if not isinstance(payload, Mapping):
        raise DORAPIError(502, "correlation projection returned an invalid format", None)
    return dict(payload)


def evidence_workflow_candidates(executions: Any) -> list[Mapping[str, Any]]:
    """Executions that can be drilled into, most recent first."""
    if not isinstance(executions, list):
        return []
    return [
        row
        for row in executions
        if isinstance(row, Mapping) and row.get("workflow_id")
    ]


def select_evidence_workflow(executions: Any, selected: Any = None) -> str | None:
    """Pick the workflow to follow: the selection if still valid, else newest."""
    candidates = evidence_workflow_candidates(executions)
    if not candidates:
        return None
    identifiers = [str(row["workflow_id"]) for row in candidates]
    if selected is not None and str(selected) in identifiers:
        return str(selected)
    return identifiers[0]


def correlation_event_rows(events: Any) -> list[dict[str, Any]]:
    """Project redacted events into display rows, chain order kept.

    The endpoint never exposes metadata payloads; this row projection reads
    only the ten redacted contract keys. Missing values render as "—".
    """
    if not isinstance(events, list):
        return []
    rows: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, Mapping):
            rows.append({"#": "—", "Hændelse": "unknown", "Aktor": "—",
                         "Tidspunkt": "—", "Korrelation": "—", "Kausalitet": "—"})
            continue
        rows.append(
            {
                "#": _display(event.get("sequence")),
                "Hændelse": _display(event.get("event_type")),
                "Aktor": _display(event.get("actor_id")),
                "Tidspunkt": _display(event.get("timestamp")),
                "Korrelation": _display(event.get("correlation_id")),
                "Kausalitet": _display(event.get("causation_id")),
            }
        )
    return rows


def unlinked_gap_lines(unlinked: Any) -> list[str]:
    """Name each source without an authoritative workflow edge, fail-closed."""
    if not isinstance(unlinked, Mapping) or not unlinked:
        return ["Kilder uden workflow-kant: ukendt (responsen manglede unlinked-sektionen)."]
    return [
        f"{name}: {reason}" for name, reason in sorted(unlinked.items())
    ]


# --------------------------------------------------------------------- #
# Event feed (issue #348): authorized tenant-scoped replayable feed
# --------------------------------------------------------------------- #


def fetch_event_feed(
    client: DORAPIClient,
    organization_id: str,
    cursor: dict[str, Any] | None = None,
    filters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch one page of the tenant-scoped feed, optionally replaying/searching."""
    params: dict[str, Any] = {
        "organization_id": organization_id,
        "limit": EVENT_FEED_LIMIT,
    }
    if isinstance(cursor, Mapping) and cursor.get("timestamp") and cursor.get("id"):
        params["after_timestamp"] = cursor["timestamp"]
        params["after_id"] = cursor["id"]
    if isinstance(filters, Mapping):
        for key in ("event_type", "actor_id", "aggregate_id", "since", "until"):
            value = filters.get(key)
            if isinstance(value, str) and value.strip():
                params[key] = value.strip()
    payload = client.get("/api/v1/execution/feed", params=params)
    if not isinstance(payload, Mapping):
        raise DORAPIError(502, "event feed returned an invalid format", None)
    return dict(payload)


def event_feed_rows(events: Any) -> list[dict[str, Any]]:
    """Project redacted feed events into display rows, feed order kept."""
    if not isinstance(events, list):
        return []
    rows: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, Mapping):
            rows.append({"Tidspunkt": "—", "Hændelse": "unknown",
                         "Workflow": "—", "Aktor": "—"})
            continue
        rows.append(
            {
                "Tidspunkt": _display(event.get("timestamp")),
                "Hændelse": _display(event.get("event_type")),
                "Workflow": _display(event.get("aggregate_id")),
                "Aktor": _display(event.get("actor_id")),
            }
        )
    return rows


def correlation_queue_rows(queue: Any) -> list[dict[str, Any]]:
    """Project the workflow-keyed queue messages from the correlation payload."""
    if not isinstance(queue, Mapping):
        return []
    return queue_message_rows(queue.get("messages"))


def correlation_receipt_rows(receipts: Any) -> list[dict[str, Any]]:
    """Project the workflow-keyed execution receipts from the correlation payload."""
    if not isinstance(receipts, Mapping):
        return []
    if not isinstance(receipts.get("executions"), list):
        return []
    rows: list[dict[str, Any]] = []
    for receipt in receipts["executions"]:
        if not isinstance(receipt, Mapping):
            rows.append({"Eksekvering": "unknown", "Task": "—",
                         "Status": "unknown", "Aktor": "—",
                         "Opdateret": "—"})
            continue
        rows.append(
            {
                "Eksekvering": _display(receipt.get("execution_id")),
                "Task": _display(receipt.get("task_type")),
                "Status": _display(receipt.get("status")),
                "Aktor": _display(receipt.get("actor_id")),
                "Opdateret": _display(receipt.get("updated_at")),
            }
        )
    return rows


def correlation_artifact_rows(artifacts: Any) -> list[dict[str, Any]]:
    """Project the workflow-keyed artifact acceptances from the correlation payload."""
    if not isinstance(artifacts, Mapping):
        return []
    if not isinstance(artifacts.get("acceptances"), list):
        return []
    rows: list[dict[str, Any]] = []
    for acceptance in artifacts["acceptances"]:
        if not isinstance(acceptance, Mapping):
            rows.append({"Acceptance": "unknown", "Repository": "—",
                         "Kontrakt": "—", "Godkendt af": "—",
                         "Godkendt": "—"})
            continue
        rows.append(
            {
                "Acceptance": _display(acceptance.get("acceptance_id")),
                "Repository": _display(acceptance.get("repository")),
                "Kontrakt": _display(acceptance.get("contract_id")),
                "Godkendt af": _display(acceptance.get("accepted_by")),
                "Godkendt": _display(acceptance.get("accepted_at")),
            }
        )
    return rows


def correlation_agent_log_rows(agent_logs: Any) -> list[dict[str, Any]]:
    """Project the workflow-keyed agent logs from the correlation payload."""
    if not isinstance(agent_logs, Mapping):
        return []
    if not isinstance(agent_logs.get("logs"), list):
        return []
    rows: list[dict[str, Any]] = []
    for log in agent_logs["logs"]:
        if not isinstance(log, Mapping):
            rows.append({"Reference": "unknown", "Størrelse": "unknown",
                         "Uploadet": "unknown"})
            continue
        rows.append(
            {
                "Reference": _display(log.get("reference")),
                "Størrelse": _display(log.get("size")),
                "Uploadet": _display(log.get("created_at")),
            }
        )
    return rows


def correlation_decision_rows(decisions: Any) -> list[dict[str, Any]]:
    """Project the workflow's gate decisions from the correlation payload."""
    if not isinstance(decisions, Mapping):
        return []
    if not isinstance(decisions.get("gates"), list):
        return []
    rows: list[dict[str, Any]] = []
    for gate in decisions["gates"]:
        if not isinstance(gate, Mapping):
            rows.append({"Gate": "unknown", "Navn": "unknown", "Beslutning": "unknown",
                         "Godkender": "unknown", "Runde": "unknown", "Besluttet": "unknown"})
            continue
        rows.append(
            {
                "Gate": _display(gate.get("gate_id")),
                "Navn": _display(gate.get("gate_name")),
                "Beslutning": _display(gate.get("decision")),
                "Godkender": _display(gate.get("approver")),
                "Runde": _display(gate.get("round")),
                "Besluttet": _display(gate.get("decided_at")),
            }
        )
    return rows


def correlation_certificate_rows(certificates: Any) -> list[dict[str, Any]]:
    """Project the workflow-keyed delivery certificates from the correlation payload."""
    if not isinstance(certificates, Mapping):
        return []
    if not isinstance(certificates.get("certificates"), list):
        return []
    rows: list[dict[str, Any]] = []
    for certificate in certificates["certificates"]:
        if not isinstance(certificate, Mapping):
            rows.append({"Certifikat": "unknown", "Kandidat": "—",
                         "Resultat": "unknown", "Kontrakt": "—",
                         "Certificeret": "—"})
            continue
        rows.append(
            {
                "Certifikat": _display(certificate.get("certificate_id")),
                "Kandidat": _display(certificate.get("candidate_id")),
                "Resultat": _display(certificate.get("result")),
                "Kontrakt": _display(certificate.get("contract_id")),
                "Certificeret": _display(certificate.get("certified_at")),
            }
        )
    return rows


def correlation_job_rows(jobs: Any) -> list[dict[str, Any]]:
    """Project the workflow's agent job records from the correlation payload."""
    if not isinstance(jobs, Mapping):
        return []
    if not isinstance(jobs.get("jobs"), list):
        return []
    rows: list[dict[str, Any]] = []
    for job in jobs["jobs"]:
        if not isinstance(job, Mapping):
            rows.append({"Job": "unknown", "Rolle": "—",
                         "Opgavetype": "unknown", "Status": "unknown",
                         "Agent": "—", "Varighed": "—", "Fejl": "—"})
            continue
        agent = job.get("agent")
        agent_text = "—"
        if isinstance(agent, Mapping):
            parts = [
                _display(agent.get(key))
                for key in ("model", "brand", "tool")
                if _display(agent.get(key)) != "—"
            ]
            agent_text = " · ".join(parts) if parts else "—"
        duration = job.get("duration_seconds")
        duration_text = (
            f"{duration:.1f}s" if isinstance(duration, (int, float)) else "—"
        )
        rows.append(
            {
                "Job": _display(job.get("job_id")),
                "Rolle": _display(job.get("role")),
                "Opgavetype": _display(job.get("task_type")),
                "Status": _display(job.get("status")),
                "Forsøg": _display(job.get("attempt")),
                "Agent": agent_text,
                "Varighed": duration_text,
                "Fejl": _display(job.get("error")),
            }
        )
    return rows


def correlation_task_budget_rows(task_budgets: Any) -> list[dict[str, Any]]:
    """Project per-task budget rows from the correlation payload, fail-closed."""
    if not isinstance(task_budgets, list):
        return []
    rows: list[dict[str, Any]] = []
    for budget in task_budgets:
        if not isinstance(budget, Mapping):
            rows.append({"Opgave": "unknown", "Type": "unknown",
                         "Budget": "—", "Forbrug": "—", "Udnyttelse": "—",
                         "Eskalering": "unknown", "Forsøg": "—",
                         "Omkostning": "—"})
            continue
        utilisation = budget.get("utilisation")
        utilisation_text = (
            f"{utilisation * 100:.0f}%"
            if isinstance(utilisation, (int, float))
            else "—"
        )
        budget_tokens = budget.get("budget_total_tokens")
        budget_text = (
            f"{budget_tokens} tok."
            if isinstance(budget_tokens, (int, float))
            else "ikke deklareret"
        )
        spent = budget.get("spent_total_tokens")
        spent_text = (
            f"{spent} tok." if isinstance(spent, (int, float)) else "ukendt"
        )
        cost = budget.get("spent_cost_usd")
        cost_text = (
            f"{cost:.4f} USD" if isinstance(cost, (int, float)) else "—"
        )
        escalation_text = _display(budget.get("escalation"))
        # An authoritative hard budget stop is recorded by the orchestrator
        # itself; only stop it when the escalation state is readable.
        if budget.get("stopped") is True and escalation_text != "unknown":
            escalation_text = f"{escalation_text} (stoppet)"
        rows.append(
            {
                "Opgave": _display(budget.get("task_id")),
                "Type": _display(budget.get("task_type")),
                "Budget": budget_text,
                "Forbrug": spent_text,
                "Udnyttelse": utilisation_text,
                "Eskalering": escalation_text,
                "Forsøg": _display(budget.get("attempt_count")),
                "Omkostning": cost_text,
            }
        )
    return rows


def correlation_task_dod_rows(tasks: Any) -> list[dict[str, Any]]:
    """Project the workflow's tasks with their DoD-gate result, fail-closed."""
    if not isinstance(tasks, list):
        return []
    rows: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, Mapping):
            rows.append({"Opgave": "unknown", "Type": "unknown",
                         "Status": "unknown", "DoD": "unknown",
                         "Fejlende items": "—"})
            continue
        dod = task.get("dod")
        if isinstance(dod, Mapping):
            dod_text = "bestået" if dod.get("passed") is True else (
                "ikke bestået" if dod.get("passed") is False else "ukendt"
            )
            failed = dod.get("failed_items")
            failed_text = (
                ", ".join(str(item) for item in failed)
                if isinstance(failed, list) and failed
                else "—"
            )
        else:
            dod_text = "ukendt"
            failed_text = "—"
        rows.append(
            {
                "Opgave": _display(task.get("task_id")),
                "Type": _display(task.get("task_type")),
                "Status": _display(task.get("status")),
                "DoD": dod_text,
                "Fejlende items": failed_text,
            }
        )
    return rows


# --------------------------------------------------------------------- #
# Evidence timeline: one merged, source-labelled projection of the chain
# --------------------------------------------------------------------- #


def _timeline_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _timeline_row(
    timestamp: datetime | None,
    source: str,
    happening: str,
    identifier: str,
    status: str,
) -> dict[str, str]:
    return {
        "Tidspunkt": timestamp.isoformat() if timestamp is not None else "—",
        "Kilde": source,
        "Hændelse": happening,
        "Id": identifier,
        "Status": status,
    }


def correlation_timeline_rows(payload: Any) -> list[dict[str, str]]:
    """Merge the correlation sections into one source-labelled timeline.

    Fail-closed: unexpected rows become explicit 'unknown' entries and rows
    without a parseable timestamp sort last with '—' — never dropped.
    """
    if not isinstance(payload, Mapping):
        return []
    entries: list[tuple[bool, datetime, dict[str, str]]] = []

    def add(timestamp: datetime | None, row: dict[str, str]) -> None:
        entries.append((timestamp is not None, timestamp or datetime.min.replace(tzinfo=timezone.utc), row))

    events = payload.get("events")
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, Mapping):
                add(None, _timeline_row(None, "hændelse", "unknown", "unknown", "unknown"))
                continue
            timestamp = _timeline_timestamp(event.get("timestamp"))
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "hændelse",
                    _display(event.get("event_type")),
                    _display(event.get("event_id")),
                    _display(event.get("actor_id")),
                ),
            )

    queue = payload.get("queue")
    messages = queue.get("messages") if isinstance(queue, Mapping) else None
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, Mapping):
                add(None, _timeline_row(None, "kø", "unknown", "unknown", "unknown"))
                continue
            timestamp = _timeline_timestamp(message.get("updated_at"))
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "kø",
                    _display(message.get("topic")),
                    _display(message.get("message_id")),
                    _display(message.get("status")),
                ),
            )

    receipts = payload.get("receipts")
    executions = receipts.get("executions") if isinstance(receipts, Mapping) else None
    if isinstance(executions, list):
        for receipt in executions:
            if not isinstance(receipt, Mapping):
                add(None, _timeline_row(None, "kvittering", "unknown", "unknown", "unknown"))
                continue
            timestamp = _timeline_timestamp(receipt.get("updated_at"))
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "kvittering",
                    _display(receipt.get("task_type")),
                    _display(receipt.get("execution_id")),
                    _display(receipt.get("status")),
                ),
            )

    artifacts = payload.get("artifacts")
    acceptances = artifacts.get("acceptances") if isinstance(artifacts, Mapping) else None
    if isinstance(acceptances, list):
        for acceptance in acceptances:
            if not isinstance(acceptance, Mapping):
                add(None, _timeline_row(None, "acceptance", "unknown", "unknown", "unknown"))
                continue
            timestamp = _timeline_timestamp(acceptance.get("accepted_at"))
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "acceptance",
                    "artifact acceptance",
                    _display(acceptance.get("acceptance_id")),
                    _display(acceptance.get("accepted_by")),
                ),
            )

    certificates_block = payload.get("certificates")
    certificates = (
        certificates_block.get("certificates")
        if isinstance(certificates_block, Mapping)
        else None
    )
    if isinstance(certificates, list):
        for certificate in certificates:
            if not isinstance(certificate, Mapping):
                add(None, _timeline_row(None, "certifikat", "unknown", "unknown", "unknown"))
                continue
            timestamp = _timeline_timestamp(certificate.get("certified_at"))
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "certifikat",
                    "delivery certificate",
                    _display(certificate.get("certificate_id")),
                    _display(certificate.get("result")),
                ),
            )

    jobs_block = payload.get("jobs")
    jobs = jobs_block.get("jobs") if isinstance(jobs_block, Mapping) else None
    if isinstance(jobs, list):
        for job in jobs:
            if not isinstance(job, Mapping):
                add(None, _timeline_row(None, "agentjob", "unknown", "unknown", "unknown"))
                continue
            timestamp = next(
                (
                    parsed
                    for parsed in (
                        _timeline_timestamp(job.get("finished_at")),
                        _timeline_timestamp(job.get("started_at")),
                        _timeline_timestamp(job.get("created_at")),
                    )
                    if parsed is not None
                ),
                None,
            )
            add(
                timestamp,
                _timeline_row(
                    timestamp,
                    "agentjob",
                    _display(job.get("task_type")),
                    _display(job.get("job_id")),
                    _display(job.get("status")),
                ),
            )

    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [row for _, _, row in entries]


# --------------------------------------------------------------------- #
# Authority (issue #348): grants, denials and derived threshold alerts
# --------------------------------------------------------------------- #


def fetch_authority(
    client: DORAPIClient, organization_id: str
) -> dict[str, Any]:
    """Fetch the tenant-scoped authority decision and grant projection."""
    payload = client.get(
        "/api/v1/execution/authority",
        params={"organization_id": organization_id, "limit": AUTHORITY_ROW_LIMIT},
    )
    if not isinstance(payload, Mapping):
        raise DORAPIError(502, "authority projection returned an invalid format", None)
    return dict(payload)


def authority_decision_rows(decisions: Any) -> list[dict[str, Any]]:
    """Project authorization decisions into display rows, newest first."""
    if not isinstance(decisions, list):
        return []
    rows: list[dict[str, Any]] = []
    for decision in decisions:
        if not isinstance(decision, Mapping):
            rows.append({"Afgørelse": "unknown", "Kommando": "—",
                         "Kapabilitet": "—", "Aktør": "—", "Tidspunkt": "—",
                         "Årsag": "—"})
            continue
        rows.append(
            {
                "Afgørelse": _display(decision.get("decision")),
                "Kommando": _display(decision.get("command_type")),
                "Kapabilitet": _display(decision.get("capability_id")),
                "Aktør": _display(decision.get("actor_id")),
                "Tidspunkt": _display(decision.get("timestamp")),
                "Årsag": _display(decision.get("reason_code")),
            }
        )
    return rows


_FAILURE_EVENT_TYPES = frozenset(
    {"WORKFLOW_FAILED", "TASK_FAILED", "EXECUTION_FAILED", "INTENT_FAILED"}
)
_DENIED_EVENT_TYPES = frozenset({"AUTHORIZATION_DENIED"})


def event_trend_rows(events: Any) -> list[dict[str, Any]]:
    """Aggregate feed rows into per-day activity and failure counts.

    Derived only from the persisted feed rows shown; events without a
    parseable timestamp count in an explicit 'ukendt' day, never dropped.
    """
    if not isinstance(events, list):
        return []
    buckets: dict[str, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, Mapping):
            continue
        day = _event_day(event.get("timestamp"))
        bucket = buckets.setdefault(
            day,
            {
                "Dag": day,
                "Hændelser": 0,
                "Fejlede": 0,
                "Nægtede": 0,
                "Policybrud": 0,
            },
        )
        bucket["Hændelser"] += 1
        event_type = str(event.get("event_type") or "")
        if event_type in _FAILURE_EVENT_TYPES:
            bucket["Fejlede"] += 1
        elif event_type == "AUTHORIZATION_DENIED":
            bucket["Nægtede"] += 1
        elif event_type == "POLICY_VIOLATED":
            bucket["Policybrud"] += 1
    return sorted(buckets.values(), key=lambda row: row["Dag"], reverse=True)


def _event_day(value: Any) -> str:
    timestamp = _timeline_timestamp(value)
    return timestamp.date().isoformat() if timestamp is not None else "ukendt"


def render_event_feed(
    client: DORAPIClient,
    organization_id: str | None,
    captured_at: str,
) -> None:
    """Read-only event feed; replay resumes from the last shown cursor.

    Fail-closed: without an organization or a readable projection the section
    reports "ukendt", never green.
    """
    st.markdown("### Hændelsesfeed (tenant-scopet)")
    if not organization_id:
        st.warning("Hændelsesfeedet er ukendt: ingen aktiv organisation er valgt.")
        return

    cursor = st.session_state.get("event_feed_cursor")
    resume = bool(st.session_state.get("event_feed_resume")) and isinstance(
        cursor, Mapping
    )
    try:
        payload = fetch_event_feed(
            client, organization_id, cursor if resume else None
        )
    except Exception:
        st.warning(
            "Hændelsesfeedet kunne ikke hentes - sektionen er ukendt, ikke grøn."
        )
        return

    rows = event_feed_rows(payload.get("events"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen hændelser at vise for dette udsnit endnu.")

    trend_rows = event_trend_rows(payload.get("events"))
    if trend_rows:
        st.markdown("#### Tendenser (pr. dag, dette udsnit)")
        st.dataframe(trend_rows, hide_index=True, use_container_width=True)
        st.caption(
            "Tendensen er kun beregnet over det viste udsnit af feedet - ikke "
            "hele historikken. Varighedstendenser findes ikke endnu: ingen "
            "global varighedshistorik er persisted."
        )

    new_cursor = payload.get("cursor")
    if isinstance(new_cursor, Mapping) and new_cursor.get("id"):
        st.session_state["event_feed_cursor"] = dict(new_cursor)
        st.session_state["event_feed_resume"] = False
    if bool(payload.get("has_more")) and isinstance(new_cursor, Mapping) and new_cursor.get("id"):
        if st.button("Hent næste side fra cursoren"):
            st.session_state["event_feed_resume"] = True
            st.rerun()

    freshness = payload.get("freshness")
    fetched_at = (
        _display(freshness.get("fetched_at"))
        if isinstance(freshness, Mapping)
        else "—"
    )
    st.caption(
        "Kilde: DOR hændelsesfeed (domain_events, redigeret uden metadata) · "
        "Replay: keyset-cursor · "
        f"Hentet: {fetched_at} · Siden vist: {captured_at}"
    )


def authority_grant_rows(grants: Any) -> list[dict[str, Any]]:
    """Project effective role grants; missing values render as "—"."""
    if not isinstance(grants, list):
        return []
    rows: list[dict[str, Any]] = []
    for grant in grants:
        if not isinstance(grant, Mapping):
            rows.append({"Aktør": "unknown", "Rolle": "—",
                         "Kapabiliteter": "—", "Tildelt": "—"})
            continue
        capabilities = grant.get("capabilities")
        capability_text = (
            ", ".join(str(item) for item in capabilities)
            if isinstance(capabilities, list) and capabilities
            else "—"
        )
        rows.append(
            {
                "Aktør": _display(grant.get("actor_id")),
                "Rolle": _display(grant.get("role_name")),
                "Kapabiliteter": capability_text,
                "Tildelt": _display(grant.get("assigned_at")),
            }
        )
    return rows


def render_authority(
    client: DORAPIClient, organization_id: str | None, captured_at: str
) -> None:
    """Read-only authority decisions and effective grants, fail-closed."""
    st.markdown("### Authority (grants og denials)")
    if not organization_id:
        st.warning("Authority-sektionen er ukendt: ingen aktiv organisation er valgt.")
        return
    try:
        payload = fetch_authority(client, organization_id)
    except Exception:
        st.warning("Authority-data kunne ikke hentes - sektionen er ukendt, ikke grøn.")
        return

    summary = payload.get("summary")
    if isinstance(summary, Mapping):
        st.caption(
            f"Beslutninger i alt: {_display(summary.get('granted'))} godkendte · "
            f"{_display(summary.get('denied'))} afviste"
        )

    rows = authority_decision_rows(payload.get("decisions"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen registrerede authorization-beslutninger endnu.")

    st.markdown("#### Aktive rolle-tildelinger")
    rows = authority_grant_rows(payload.get("grants"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen aktive rolle-tildelinger i organisationen.")

    st.caption(
        f"Kilde: DOR authority-projektion (authorization-audit events uden "
        f"metadata-payloads + rolle-tildelinger) · Senest hentet: {captured_at}"
    )


def fetch_alerts(client: DORAPIClient, organization_id: str) -> dict[str, Any]:
    """Fetch the derived threshold alerts over authoritative sources."""
    payload = client.get(
        "/api/v1/execution/alerts",
        params={"organization_id": organization_id},
    )
    if not isinstance(payload, Mapping):
        raise DORAPIError(502, "alerts projection returned an invalid format", None)
    return dict(payload)


def summarize_alerts(alerts: Any) -> dict[str, int]:
    """Count alerts per severity; unknown severities are never green."""
    if not isinstance(alerts, list):
        return {"critical": 0, "warning": 0, "unknown": 0}
    counts = {"critical": 0, "warning": 0}
    unknown = 0
    for alert in alerts:
        severity = (
            str(alert.get("severity") or "").strip().lower()
            if isinstance(alert, Mapping)
            else ""
        )
        if severity in counts:
            counts[severity] += 1
        else:
            unknown += 1
    counts["unknown"] = unknown
    return counts


def alert_rows(alerts: Any) -> list[dict[str, Any]]:
    """Project threshold alerts into display rows, fail-closed."""
    if not isinstance(alerts, list):
        return []
    rows: list[dict[str, Any]] = []
    for alert in alerts:
        if not isinstance(alert, Mapping):
            rows.append({"Komponent": "unknown", "Alvorlighed": "unknown",
                         "Observation": "—", "Tærskel": "—", "Detalje": "—"})
            continue
        threshold = alert.get("threshold")
        threshold_text = "—" if threshold is None else str(threshold)
        rows.append(
            {
                "Komponent": _display(alert.get("component")),
                "Alvorlighed": _display(alert.get("severity")),
                "Observation": _display(alert.get("observed")),
                "Tærskel": threshold_text,
                "Detalje": _display(alert.get("detail")),
            }
        )
    return rows


def render_alerts(
    client: DORAPIClient, organization_id: str | None, captured_at: str
) -> None:
    """Read-only threshold alerts; an unreadable source is never green."""
    st.markdown("### Alerts og tærskler")
    if not organization_id:
        st.warning("Alerts er ukendte: ingen aktiv organisation er valgt.")
        return
    try:
        payload = fetch_alerts(client, organization_id)
    except Exception:
        st.warning("Alerts kunne ikke hentes - sektionen er ukendt, ikke grøn.")
        return

    counts = summarize_alerts(payload.get("alerts"))
    columns = st.columns(3)
    columns[0].metric("Kritiske", counts["critical"])
    columns[1].metric("Advarsler", counts["warning"])
    columns[2].metric("Ukendt alvorlighed", counts["unknown"])

    rows = alert_rows(payload.get("alerts"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen tærskeloverskridelser i den aktive organisation.")

    thresholds = payload.get("thresholds")
    if isinstance(thresholds, Mapping):
        threshold_text = " · ".join(
            f"{name}: {value}" for name, value in sorted(thresholds.items())
        )
        st.caption(f"Tærskler: {threshold_text}")
    else:
        st.caption("Tærskler: ukendt (responsen manglede thresholds-sektionen).")

    st.caption(
        f"Kilde: DOR alert-projektion (afledt af kø, pipeline-snapshots og "
        f"authorization-audit) · Senest hentet: {captured_at}"
    )


def fetch_queue_ops(
    client: DORAPIClient, organization_id: str
) -> dict[str, Any]:
    """Fetch the tenant-scoped queue and worker projection."""
    payload = client.get(
        "/api/v1/execution/queue",
        params={"organization_id": organization_id, "limit": QUEUE_ROW_LIMIT},
    )
    if not isinstance(payload, Mapping):
        raise DORAPIError(502, "queue projection returned an invalid format", None)
    return dict(payload)


def queue_message_rows(messages: Any) -> list[dict[str, Any]]:
    """Project queued messages into display rows, newest first.

    The endpoint never exposes payloads or credentials; missing values
    render as "—".
    """
    if not isinstance(messages, list):
        return []
    rows: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, Mapping):
            rows.append({"Emne": "unknown", "Status": "unknown",
                         "Forsøg": "—", "Worker": "—", "Lease": "—",
                         "Opdateret": "—"})
            continue
        lease_text = _display(message.get("lease_state"))
        if lease_text == "active" and message.get("lease_until"):
            lease_text = f"aktiv til {message['lease_until']}"
        rows.append(
            {
                "Emne": _display(message.get("topic")),
                "Status": _display(message.get("status")),
                "Forsøg": _display(message.get("attempts")),
                "Worker": _display(message.get("worker_id")),
                "Lease": lease_text,
                "Opdateret": _display(message.get("updated_at")),
            }
        )
    return rows


def llm_call_rows(llm_calls: Any) -> list[dict[str, Any]]:
    """Project governed LLM calls into display rows, newest first.

    The endpoint never exposes values, provenance or fencing tokens;
    missing values render as "—".
    """
    if not isinstance(llm_calls, list):
        return []
    rows: list[dict[str, Any]] = []
    for call in llm_calls:
        if not isinstance(call, Mapping):
            rows.append({"Nøgle": "unknown", "Fingeraftryk": "—",
                         "Status": "unknown", "Fejlklasse": "—",
                         "Lease": "—", "Opdateret": "—"})
            continue
        rows.append(
            {
                "Nøgle": _display(call.get("idempotency_key")),
                "Fingeraftryk": _display(call.get("prompt_fingerprint")),
                "Status": _display(call.get("status")),
                "Fejlklasse": _display(call.get("failure_class")),
                "Lease": _display(call.get("lease_state")),
                "Opdateret": _display(call.get("updated_at")),
            }
        )
    return rows


def worker_rows(workers: Any) -> list[dict[str, Any]]:
    """Project registered worker identities; disabled workers stay visible."""
    if not isinstance(workers, list):
        return []
    rows: list[dict[str, Any]] = []
    for worker in workers:
        if not isinstance(worker, Mapping):
            rows.append({"Worker": "unknown", "Kapabiliteter": "—",
                         "Status": "unknown", "Instans": "—",
                         "Seneste heartbeat": "—", "Friskhed": "unknown"})
            continue
        capabilities = worker.get("capabilities")
        capability_text = (
            ", ".join(str(item) for item in capabilities)
            if isinstance(capabilities, list) and capabilities
            else "—"
        )
        status = "deaktiveret" if worker.get("disabled") else "aktiv"
        rows.append(
            {
                "Worker": _display(worker.get("service_id")),
                "Kapabiliteter": capability_text,
                "Status": status,
                "Instans": _display(worker.get("instance_id")),
                "Seneste heartbeat": _display(worker.get("last_seen_at")),
                "Friskhed": _display(worker.get("freshness")),
            }
        )
    return rows


def summarize_queue_ops(summary: Any) -> dict[str, int]:
    """Derive headline counts; unknown statuses never count as green."""
    if not isinstance(summary, Mapping):
        return {"pending": 0, "leased": 0, "dead_letter": 0, "unknown": 0, "total": 0}
    return {
        "pending": _nonnegative_int(summary.get("pending")),
        "leased": _nonnegative_int(summary.get("leased")),
        "dead_letter": _nonnegative_int(summary.get("dead_letter")),
        "unknown": _nonnegative_int(summary.get("unknown")),
        "total": _nonnegative_int(summary.get("total")),
    }


AUDIT_SEARCH_FIELDS = (
    "event_type",
    "actor_id",
    "aggregate_id",
    "since",
    "until",
)


def audit_search_filters() -> dict[str, str]:
    """Active audit-search filters from session state, empty when cleared."""
    stored = st.session_state.get("audit_search_filters")
    if not isinstance(stored, Mapping):
        return {}
    return {
        key: str(stored[key]).strip()
        for key in AUDIT_SEARCH_FIELDS
        if isinstance(stored.get(key), str) and stored[key].strip()
    }


def render_audit_search(
    client: DORAPIClient,
    organization_id: str | None,
    captured_at: str,
) -> None:
    """Search the authoritative audit feed by type, actor, aggregate and window.

    Fail-closed: without an organization or a readable projection the section
    reports "ukendt", never green. The search never widens the tenant scope.
    """
    st.markdown("### Audit-søgning (autoriséret feed)")
    if not organization_id:
        st.warning("Audit-søgningen er ukendt: ingen aktiv organisation er valgt.")
        return

    filters = audit_search_filters()
    with st.form("audit_search_form"):
        left, mid, right = st.columns(3)
        event_type = left.text_input(
            "Hændelsestype (EventType-navn)",
            value=filters.get("event_type", ""),
        )
        actor_id = mid.text_input(
            "Aktør", value=filters.get("actor_id", "")
        )
        aggregate_id = right.text_input(
            "Aggregate (fx workflow-id)", value=filters.get("aggregate_id", "")
        )
        left2, right2 = st.columns(2)
        since = left2.text_input(
            "Fra (ISO-tidspunkt)", value=filters.get("since", "")
        )
        until = right2.text_input(
            "Til (ISO-tidspunkt)", value=filters.get("until", "")
        )
        submitted = st.form_submit_button("Søg i audit-feedet")
    if submitted:
        st.session_state["audit_search_filters"] = {
            "event_type": event_type,
            "actor_id": actor_id,
            "aggregate_id": aggregate_id,
            "since": since,
            "until": until,
        }
        st.rerun()

    filters = audit_search_filters()
    if not filters:
        st.info("Indtast kriterier og søg - feedet vises kun ved aktiv søgning.")
        return

    try:
        payload = fetch_event_feed(client, organization_id, None, filters)
    except Exception:
        st.warning(
            "Audit-søgningen kunne ikke hentes - sektionen er ukendt, ikke grøn."
        )
        return

    rows = event_feed_rows(payload.get("events"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen hændelser matcher søgekriterierne i dette udsnit.")
    if st.button("Nulstil søgning"):
        st.session_state["audit_search_filters"] = {}
        st.rerun()

    echoed = payload.get("filters")
    if isinstance(echoed, Mapping) and echoed:
        st.caption("Anvendte filtre: " + ", ".join(
            f"{key}={value}" for key, value in sorted(echoed.items())
        ))
    freshness = payload.get("freshness")
    fetched_at = (
        _display(freshness.get("fetched_at"))
        if isinstance(freshness, Mapping)
        else "—"
    )
    st.caption(
        f"Kilde: DOR hændelsesfeed (domain_events, tenant-scopet, uden "
        f"metadata) · Hentet: {fetched_at} · Siden vist: {captured_at}"
    )


def render_queue_ops(
    client: DORAPIClient, organization_id: str | None, captured_at: str
) -> None:
    """Read-only queue and worker operations, fail-closed like every section."""
    st.markdown("### Kø og workers")
    if not organization_id:
        st.warning("Kø-sektionen er ukendt: ingen aktiv organisation er valgt.")
        return
    try:
        payload = fetch_queue_ops(client, organization_id)
    except Exception:
        st.warning("Kø-data kunne ikke hentes - sektionen er ukendt, ikke grøn.")
        return

    counts = summarize_queue_ops(payload.get("summary"))
    columns = st.columns(5)
    columns[0].metric("I kø (pending)", counts["pending"])
    columns[1].metric("Under udførelse (leased)", counts["leased"])
    columns[2].metric("Dødbog (dead letter)", counts["dead_letter"])
    columns[3].metric("Ukendt status", counts["unknown"])
    columns[4].metric("Beskeder i alt", counts["total"])

    rows = queue_message_rows(payload.get("messages"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Der er ingen beskeder i organisationens kø endnu.")

    st.markdown("#### Registrerede workers")
    rows = worker_rows(payload.get("workers"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen workers registreret i organisationen.")

    freshness = payload.get("worker_freshness")
    if isinstance(freshness, Mapping):
        st.caption(
            f"Worker-friskhed (afledt af persisted heartbeats): "
            f"{freshness.get('fresh') or 0} friske · "
            f"{freshness.get('stale') or 0} forældede · "
            f"{freshness.get('unknown') or 0} ukendte · "
            f"tærskel: {freshness.get('threshold_seconds') or '—'}s"
        )
    else:
        st.caption("Worker-friskhed: ukendt (responsen manglede worker_freshness).")

    st.markdown("#### Styrings-LLM-kald (organisation-niveau)")
    rows = llm_call_rows(payload.get("llm_calls"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen styrende LLM-kald registreret i organisationen endnu.")
    st.caption(
        "Nøglet per (organisation, idempotency-nøgle) - aldrig joinet til et "
        "workflow (tabellen har ingen workflow-kolonne). Svar, proveniens og "
        "fencing-token vises aldrig; lease-friskhed er afledt ved læsetid."
    )

    st.caption(
        f"Kilde: DOR kø-projektion (tenant-scopet, uden payloads og nøgler) · "
        f"Senest hentet: {captured_at} · Seneste {QUEUE_ROW_LIMIT} beskeder"
    )


def render_evidence_chain(
    client: DORAPIClient,
    organization_id: str | None,
    executions: list[dict[str, Any]],
    captured_at: str,
) -> None:
    """Read-only evidence chain for the most recent execution.

    Fail-closed: without an organization, an execution, or a readable
    projection the section reports "ukendt", never green.
    """
    st.markdown("### Evidence chain (seneste eksekvering)")
    if not organization_id:
        st.warning("Evidence chain er ukendt: ingen aktiv organisation er valgt.")
        return
    candidates = evidence_workflow_candidates(executions)
    if not candidates:
        st.info("Ingen eksekvering at følge i den aktive organisations pipeline.")
        return
    labels = {
        str(row["workflow_id"]): (
            f"{_display(row.get('project_name'))} · {row['workflow_id']} · "
            f"{_display(row.get('current_state'))}"
        )
        for row in candidates
    }
    workflow_id = st.selectbox(
        "Følg workflow (drill-down)",
        [str(row["workflow_id"]) for row in candidates],
        format_func=lambda identifier: labels.get(identifier, identifier),
    )

    try:
        payload = fetch_correlation(client, organization_id, workflow_id)
    except Exception:
        st.warning(
            f"Evidence chain for {workflow_id} kunne ikke hentes - sektionen er "
            "ukendt, ikke grøn."
        )
        return

    workflow = payload.get("workflow")
    if isinstance(workflow, Mapping):
        state = _display(workflow.get("current_state"))
        project = _display(workflow.get("project_name"))
        gate = workflow.get("blocking_gate")
        gate_text = "—"
        if isinstance(gate, Mapping) and gate.get("gate_id"):
            gate_text = f"{gate.get('gate_id')} ({_display(gate.get('decision'))})"
        st.caption(
            f"Projekt: {project} · Tilstand: {state} · Blocking gate: {gate_text}"
        )

    total = payload.get("total_recorded_events")
    count = payload.get("event_count")
    truncated = bool(payload.get("truncated"))
    rows = correlation_event_rows(payload.get("events"))
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen hændelser registreret på workflowets aggregate endnu.")
    if truncated:
        st.warning(
            f"Kæden er trunkeret: {count} af {total} hændelser vises "
            f"(grænse {payload.get('limit') or CORRELATION_EVENT_LIMIT})."
        )

    st.markdown("#### Kø (workflowets beskeder)")
    queue_rows = correlation_queue_rows(payload.get("queue"))
    if queue_rows:
        st.dataframe(queue_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen kø-beskeder med en persisted workflow-kant for denne "
            "eksekvering endnu."
        )

    st.markdown("#### Execution receipts (workflowets kvitteringer)")
    receipt_rows = correlation_receipt_rows(payload.get("receipts"))
    if receipt_rows:
        st.dataframe(receipt_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen execution receipts med en persisted workflow-kant for denne "
            "eksekvering endnu."
        )

    st.markdown("#### Artifact acceptances (workflowets accepter)")
    artifact_rows = correlation_artifact_rows(payload.get("artifacts"))
    if artifact_rows:
        st.dataframe(artifact_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen artifact acceptances med en persisted workflow-kant for denne "
            "eksekvering endnu."
        )

    st.markdown("#### Delivery certificates (workflowets certifikater)")
    certificate_rows = correlation_certificate_rows(payload.get("certificates"))
    if certificate_rows:
        st.dataframe(certificate_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen delivery certificates med en persisted workflow-kant for denne "
            "eksekvering endnu."
        )

    st.markdown("#### Agentlogs (workflowets agentkørsler)")
    agent_log_rows = correlation_agent_log_rows(payload.get("agent_logs"))
    if agent_log_rows:
        st.dataframe(agent_log_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen agentlogs med en persisted workflow-kant for denne eksekvering "
            "endnu. Indhold løses via sha256-referencen og verificeres ved læsning."
        )

    st.markdown("#### Gate-beslutninger (workflowets beslutningstilstand)")
    decision_rows = correlation_decision_rows(payload.get("decisions"))
    if decision_rows:
        st.dataframe(decision_rows, hide_index=True, use_container_width=True)
    else:
        st.info(
            "Ingen gates registreret på workflowet endnu. Beslutninger projekteres "
            "fra det autoritative snapshot; regulære beslutninger bærer ikke "
            "tidsstempel og vises som —."
        )

    st.markdown("#### Agentjobs (workflowets job-recordser)")
    job_rows = correlation_job_rows(payload.get("jobs"))
    if job_rows:
        st.dataframe(job_rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen agentjobs registreret på workflowet endnu.")

    jobs_block = payload.get("jobs")
    task_budgets = (
        jobs_block.get("task_budgets") if isinstance(jobs_block, Mapping) else None
    )
    st.markdown("#### Opgavebudgetter (task-niveau, token-forbrug)")
    budget_rows = correlation_task_budget_rows(task_budgets)
    if budget_rows:
        st.dataframe(budget_rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen opgavebudgetter at vise for dette workflow endnu.")
    st.caption(
        "Budgetter deklareres pr. task eller via organisationens standard; "
        "udnyttelse ≥80 % eskalerer som advarsel og ≥100 % som kritisk. "
        "Et ikke-deklareret budget og ukendt forbrug vises som sådan — aldrig grønt."
    )

    workflow_block = payload.get("workflow")
    tasks = (
        workflow_block.get("tasks")
        if isinstance(workflow_block, Mapping)
        else None
    )
    st.markdown("#### DoD-gate (opgavechecklister)")
    dod_rows = correlation_task_dod_rows(tasks)
    if dod_rows:
        st.dataframe(dod_rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen opgaver med DoD-checkliste på dette workflow endnu.")
    st.caption(
        "Checklisten stamps ved opgavekompilering og verificeres før et "
        "resultat accepteres; et item der ikke kan verificeres er fejlende — "
        "aldrig antaget bestået. Fritekst-acceptkriterier verificeres ikke."
    )

    st.markdown("#### Samlet tidslinje (kilde-mærket)")
    timeline_rows = correlation_timeline_rows(payload)
    if timeline_rows:
        st.dataframe(timeline_rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen tidslinje at vise for dette workflow endnu.")

    st.markdown("#### Kilder uden autoritativ workflow-kant")
    for line in unlinked_gap_lines(payload.get("unlinked")):
        st.caption(line)

    freshness = payload.get("freshness")
    fetched_at = (
        _display(freshness.get("fetched_at"))
        if isinstance(freshness, Mapping)
        else "—"
    )
    st.caption(
        f"Kilde: DOR korrelationsprojektion (tenant-scopet, redigeret uden "
        f"metadata-payloads) · Hentet: {fetched_at} · Siden vist: {captured_at}"
    )


def _render_service_state(label: str, payload: Any, *, expected: str) -> None:
    data = _mapping(payload)
    status = data.get("status") if data else None
    if status == expected:
        st.success(f"{label}: {expected}")
    elif isinstance(status, str) and status:
        st.error(f"{label}: {status}")
    else:
        st.warning(f"{label}: Status kan ikke fastslås")


@st.fragment(run_every="15s")
def render_factory_ops(
    client: DORAPIClient, organization_id: str, captured_at: str
) -> None:
    """Read-only factory operations: incidents and the self-repair chain.

    Every value names its source and freshness; an unreadable milestone
    is shown as an error, never as green.
    """
    st.markdown("### Fabrik: incidenter og selvreparation")
    if not organization_id:
        st.warning(
            "Fabrik-sektionen er ukendt: ingen aktiv organisation er valgt."
        )
        return
    try:
        incidents, assignments, errors = fetch_factory_ops(client, organization_id)
    except Exception:
        st.warning("Fabrik-data kunne ikke hentes - sektionen er ukendt, ikke grøn.")
        return

    counts = summarize_factory_ops(incidents, assignments)
    columns = st.columns(5)
    columns[0].metric("Åbne incidenter", counts["incidents_open"])
    columns[1].metric("Anerkendte", counts["incidents_acknowledged"])
    columns[2].metric("Løste", counts["incidents_resolved"])
    columns[3].metric("Åbne opdrag", counts["assignments_open"])
    columns[4].metric(
        "Verificerede med evidens", counts["verified_with_evidence"]
    )
    if counts["incidents_unknown"] or counts["assignments_unknown"]:
        st.warning(
            f"{counts['incidents_unknown'] + counts['assignments_unknown']} "
            "rækker har ukendt status og tælles ikke som grønne."
        )

    st.markdown("#### Incidenter")
    rows = factory_incident_rows(incidents)
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen incidenter registreret på de seneste milepæle.")

    st.markdown("#### Reparationsopdrag")
    rows = factory_assignment_rows(assignments)
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen reparationsopdrag registreret på de seneste milepæle.")

    for error in errors:
        st.warning(error)
    st.caption(
        f"Kilde: DOR API (tenant-scopede factory-endpoints) · Senest hentet: "
        f"{captured_at} · Seneste {FACTORY_MILESTONE_LIMIT} milepæle"
    )


def render_command_center(
    client: DORAPIClient, organization_id: str | None = None
) -> None:
    """Render a read-only, auto-refreshing operational overview."""
    st.markdown('<div class="eyebrow">DOR / OPERATIONS</div>', unsafe_allow_html=True)
    st.title("DOR Command Center")
    st.caption(
        "Driftsoverblik for den aktive organisations pipeline. "
        "Opdateres automatisk hvert 15. sekund."
    )

    health: Any = None
    readiness: Any = None
    executions: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        health = client.health()
    except DORAPIError as exc:
        errors.append(f"API liveness kunne ikke hentes (HTTP {exc.status_code}).")
    except Exception:
        errors.append("API liveness kunne ikke hentes.")

    try:
        readiness = client.readiness()
    except DORAPIError as exc:
        errors.append(f"Database-readiness kunne ikke hentes (HTTP {exc.status_code}).")
    except Exception:
        errors.append("Database-readiness kunne ikke hentes.")

    try:
        payload = client.get("/api/v1/execution")
        if isinstance(payload, list):
            executions = [dict(row) for row in payload if isinstance(row, Mapping)]
        else:
            errors.append("Execution-endpointet returnerede et ugyldigt format.")
    except DORAPIError as exc:
        errors.append(f"Pipeline-overblikket kunne ikke hentes (HTTP {exc.status_code}).")
    except Exception:
        errors.append("Pipeline-overblikket kunne ikke hentes.")

    captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    left, right = st.columns(2)
    with left:
        _render_service_state("API", health, expected="ok")
    with right:
        _render_service_state("Database", readiness, expected="ready")

    counts = summarize_executions(executions)
    st.markdown("### Pipeline")
    columns = st.columns(5)
    columns[0].metric("Workflows", counts["workflows"])
    columns[1].metric("Aktive", counts["active"])
    columns[2].metric("Afventer handling", counts["attention"])
    columns[3].metric("Fejlede", counts["failed"])
    columns[4].metric("Åbne opgaver", counts["open_tasks"])

    st.markdown("### Aktuelle eksekveringer")
    states = execution_state_options(executions)
    selected_state = st.selectbox("Filtrér efter tilstand", ["alle"] + states)
    visible = filter_executions(executions, selected_state)
    if visible:
        st.dataframe(
            [
                {
                    "Projekt": row.get("project_name") or "—",
                    "Workflow": row.get("workflow_id") or "—",
                    "Tilstand": row.get("current_state") or "unknown",
                    "Åbne opgaver": row.get("task_open", 0),
                    "Opgaver i alt": row.get("task_total", 0),
                    "Kræver": row.get("action_required") or "none",
                    "Senest opdateret": row.get("updated_at") or "—",
                }
                for row in visible
            ],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("Ingen eksekveringer matcher det valgte tilstandsfilter.")

    for error in errors:
        st.warning(error)

    st.caption(f"Senest hentet: {captured_at} · Kilde: DOR API")

    render_evidence_chain(client, organization_id, executions, captured_at)

    render_event_feed(client, organization_id, captured_at)

    render_audit_search(client, organization_id, captured_at)

    render_queue_ops(client, organization_id, captured_at)

    render_authority(client, organization_id, captured_at)

    render_alerts(client, organization_id, captured_at)

    render_factory_ops(client, organization_id or "", captured_at)

    with st.expander("Datadækning og begrænsninger"):
        st.write(
            "Denne version viser verificerbare API- og database-healthchecks, "
            "pipeline-eksekveringer fra den aktive organisation, evidence chain "
            "pr. valgt workflow (drill-down; korrelationsprojektion uden "
            "metadata-payloads, med eksplicitte unlinked-gaps og en samlet, "
            "kilde-mærket tidslinje), tilstandsfilter på eksekveringerne, den durable kø og de "
            "registrerede workers (uden payloads/nøgler; worker-friskhed er "
            "afledt af persisted heartbeats) samt fabrikens "
            "incidenter og selvreparationskæde (diagnose, reparationsopdrag, "
            "uafhængig verificering) fra de seneste milepæle. Alt er read-only "
            "og tenant-scopet. Aktivitets- og fejltendenser pr. dag er afledt "
            "af det viste feed-udsnit, og audit-søgningen spørrer det samme "
            "autorisérede feed med filtre. Den viser endnu ikke varighedstendenser, "
            "individuelle agentjob eller distribuerede traces. "
            "De eksisterende OperationsMetrics-standardværdier er demo-fixtures "
            "og vises derfor ikke som live-tal."
        )
