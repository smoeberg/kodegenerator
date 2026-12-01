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
    if executions:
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
                for row in executions
            ],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("Der er ingen eksekveringer i den aktive organisations pipeline.")

    for error in errors:
        st.warning(error)

    st.caption(f"Senest hentet: {captured_at} · Kilde: DOR API")

    with st.expander("Datadækning og begrænsninger"):
        st.write(
            "Denne første version viser verificerbare API- og database-healthchecks "
            "samt pipeline-eksekveringer fra den aktive organisation. Den viser endnu "
            "ikke et globalt hændelsesfeed, individuelle agentjob, worker-heartbeats, "
            "køhistorik, audit-søgning eller distribuerede traces. De eksisterende "
            "OperationsMetrics-standardværdier er demo-fixtures og vises derfor ikke "
            "som live-tal."
        )
