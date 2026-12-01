"""Read-only DOR Command Center built on canonical authenticated API projections.

The first slice shows only data with an authoritative source: API liveness/readiness
and the active organization's pipeline execution summaries. Demo OperationsMetrics
fixtures are deliberately not presented as live telemetry. Missing source fields stay
unknown instead of being silently converted to healthy zero values.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Mapping

import streamlit as st

from dashboard.api_client import DORAPIClient, DORAPIError

_TERMINAL_STATES = {"released", "failed", "cancelled"}
_ATTENTION_ACTIONS = {"human_decision", "rejected"}


def summarize_executions(
    rows: list[dict[str, Any]] | None,
) -> dict[str, int | None]:
    """Derive counts; return None whenever required source data is incomplete."""
    if rows is None:
        return {
            "workflows": None,
            "active": None,
            "attention": None,
            "failed": None,
            "open_tasks": None,
        }

    valid = [row for row in rows if isinstance(row, Mapping)]
    states = [
        str(row.get("current_state") or "").strip().lower() for row in valid
    ]
    actions = [
        str(row.get("action_required") or "").strip().lower() for row in valid
    ]
    task_counts = [_nonnegative_int(row.get("task_open")) for row in valid]
    state_data_complete = all(states)
    action_data_complete = all(actions)
    task_data_complete = all(value is not None for value in task_counts)

    return {
        "workflows": len(valid),
        "active": (
            sum(state not in _TERMINAL_STATES for state in states)
            if state_data_complete
            else None
        ),
        "attention": (
            sum(action in _ATTENTION_ACTIONS for action in actions)
            if action_data_complete
            else None
        ),
        "failed": (
            sum(state == "failed" for state in states)
            if state_data_complete
            else None
        ),
        "open_tasks": (
            sum(value for value in task_counts if value is not None)
            if task_data_complete
            else None
        ),
    }


def _nonnegative_int(value: Any) -> int | None:
    """Parse a real non-negative integer; missing or malformed is unknown."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= 0 and str(value).strip() == str(parsed) else None


def _display_count(value: int | None) -> int | str:
    return value if value is not None else "—"


def incident_table_rows(incidents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project only safe, bounded incident fields into the read-only GUI."""
    return [
        {
            "Incident": str(row.get("incident_id") or "—"),
            "Status": str(row.get("status") or "unknown"),
            "Alvor": str(row.get("severity") or "unknown"),
            "Milestone": str(row.get("milestone_id") or "—"),
            "Execution": str(row.get("execution_id") or "—"),
            "Kandidat": str(row.get("candidate_commit_sha") or "—")[:12],
            "Oprettet": str(row.get("created_at") or "—"),
        }
        for row in incidents
        if isinstance(row, Mapping)
    ]


def _mapping(payload: Any) -> Mapping[str, Any] | None:
    return payload if isinstance(payload, Mapping) else None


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
def render_command_center(client: DORAPIClient) -> None:
    """Render a read-only, auto-refreshing operational overview."""
    st.markdown('<div class="eyebrow">DOR / OPERATIONS</div>', unsafe_allow_html=True)
    st.title("DOR Command Center")
    st.caption(
        "Driftsoverblik for den aktive organisations pipeline. "
        "Opdateres automatisk hvert 15. sekund."
    )

    health: Any = None
    readiness: Any = None
    executions: list[dict[str, Any]] | None = None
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
    columns[0].metric("Workflows", _display_count(counts["workflows"]))
    columns[1].metric("Aktive", _display_count(counts["active"]))
    columns[2].metric("Afventer handling", _display_count(counts["attention"]))
    columns[3].metric("Fejlede", _display_count(counts["failed"]))
    columns[4].metric("Åbne opgaver", _display_count(counts["open_tasks"]))

    st.markdown("### Aktuelle eksekveringer")
    if executions:
        st.dataframe(
            [
                {
                    "Projekt": row.get("project_name") or "—",
                    "Workflow": row.get("workflow_id") or "—",
                    "Tilstand": row.get("current_state") or "unknown",
                    "Åbne opgaver": (
                        row.get("task_open")
                        if row.get("task_open") is not None
                        else "—"
                    ),
                    "Opgaver i alt": (
                        row.get("task_total")
                        if row.get("task_total") is not None
                        else "—"
                    ),
                    "Kræver": row.get("action_required") or "unknown",
                    "Senest opdateret": row.get("updated_at") or "—",
                }
                for row in executions
            ],
            hide_index=True,
            use_container_width=True,
        )
    elif executions is None:
        st.warning("Pipeline-status kan ikke fastslås, fordi datakilden ikke kunne læses.")
    else:
        st.info("Der er ingen eksekveringer i den aktive organisations pipeline.")

    organization_id = str(st.session_state.get("organization_id") or "").strip()
    incidents: list[dict[str, Any]] | None = None
    if organization_id:
        try:
            payload = client.get(
                f"/api/v1/factory/organizations/{organization_id}/incidents"
            )
            if isinstance(payload, Mapping) and isinstance(payload.get("incidents"), list):
                incidents = [
                    dict(row) for row in payload["incidents"]
                    if isinstance(row, Mapping)
                ]
            else:
                errors.append("Incident-endpointet returnerede et ugyldigt format.")
        except DORAPIError as exc:
            errors.append(f"Incidents kunne ikke hentes (HTTP {exc.status_code}).")
        except Exception:
            errors.append("Incidents kunne ikke hentes.")
    else:
        errors.append("Organisationens incident-scope kan ikke fastslås.")

    st.markdown("### Incidents")
    if incidents:
        st.dataframe(
            incident_table_rows(incidents),
            hide_index=True,
            use_container_width=True,
        )
    elif incidents is None:
        st.warning("Incident-status kan ikke fastslås fra datakilden.")
    else:
        st.info("Der er ingen registrerede incidents i den aktive organisation.")

    for error in errors:
        st.warning(error)

    st.caption(
        f"Senest hentet: {captured_at} · Kilde: DOR API · "
        "Scope: aktiv organisation"
    )

    with st.expander("Datadækning og begrænsninger"):
        st.write(
            "Denne første version viser verificerbare API- og database-healthchecks "
            "samt pipeline-eksekveringer fra den aktive organisation. Manglende felter "
            "og utilgængelige datakilder vises som ukendte — ikke som nul. Den viser "
            "endnu ikke et globalt hændelsesfeed, individuelle agentjob, "
            "worker-heartbeats, køhistorik, audit-søgning eller distribuerede traces. "
            "De eksisterende OperationsMetrics-standardværdier er demo-fixtures og "
            "vises derfor ikke som live-tal."
        )
