"""Fabrik → Kørsel: what a milestone run is doing, for the board.

Reads the milestone state, the run log and the agent logs that the factory
worker records in DOR (``/api/v1/factory/...``). The view shows; it decides
nothing. The pure functions below build what is shown and are tested on
their own; ``render_factory_run`` draws them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LEVEL_ICONS = {"debug": "·", "info": "ℹ️", "warning": "⚠️", "error": "⛔"}
STATUS_ICONS = {
    "merged": "✅",
    "passed": "✅",
    "approved": "✅",
    "corrected": "✅",
    "pending": "⏳",
    "started": "▶️",
    "running": "▶️",
    "awaiting_review": "👀",
    "awaiting_approval": "👀",
    "waiting": "⏸️",
    "failed": "❌",
    "escalated": "🔺",
    "exception": "⛔",
    "discarded": "🗑️",
    "stale": "♻️",
    "rebuild": "♻️",
}
STAGES = ("fact_check", "level1", "security", "level2")
STAGE_LABELS = {
    "fact_check": "Faktakontrol",
    "level1": "Niveau 1",
    "security": "Sikkerhed",
    "level2": "Niveau 2",
}
MAX_EVENTS = 5000


class FactoryRunViewError(RuntimeError):
    pass


def _base(organization_id: str) -> str:
    return f"/api/v1/factory/organizations/{organization_id}"


def _icon(status: Any) -> str:
    return f"{STATUS_ICONS.get(str(status), '')} {status}".strip()


# --------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------- #
def list_milestones(client: Any, organization_id: str) -> list[dict[str, Any]]:
    return list(
        client.get(f"{_base(organization_id)}/milestones").get("milestones") or []
    )


def milestone_state(
    client: Any, organization_id: str, milestone_id: str
) -> dict[str, Any]:
    return client.get(f"{_base(organization_id)}/milestones/{milestone_id}")


def fetch_events(
    client: Any,
    organization_id: str,
    milestone_id: str,
    *,
    after_id: int = 0,
    limit: int = MAX_EVENTS,
) -> list[dict[str, Any]]:
    """All events after ``after_id``, page by page, at most ``limit``."""
    events: list[dict[str, Any]] = []
    cursor = after_id
    while len(events) < limit:
        page = client.get(
            f"{_base(organization_id)}/milestones/{milestone_id}/events",
            params={"after_id": cursor, "limit": min(2000, limit - len(events))},
        )
        batch = list(page.get("events") or [])
        events.extend(batch)
        if len(batch) < 2000:
            break
        cursor = int(page.get("last_id") or batch[-1]["event_id"])
    return events


def agent_log(client: Any, organization_id: str, reference: str) -> dict[str, Any]:
    if not str(reference).startswith("sha256:"):
        raise FactoryRunViewError(f"ugyldig agentlog-reference {reference!r}")
    return client.get(
        f"{_base(organization_id)}/agent-logs/{reference.split(':', 1)[1]}"
    )


# --------------------------------------------------------------------- #
# What is shown
# --------------------------------------------------------------------- #
def overview(state: Mapping[str, Any]) -> dict[str, Any]:
    packages = dict(state.get("packages") or {})
    merged = sum(1 for p in packages.values() if p.get("status") == "merged")
    sprints = list(state.get("sprints") or [])
    current = sprints[-1] if sprints else {}
    return {
        "milestone_id": state.get("milestone_id"),
        "status": state.get("status"),
        "branch": state.get("branch"),
        "review_mode": state.get("review_mode"),
        "packages_total": len(packages),
        "packages_merged": merged,
        "sprints_planned": len(state.get("sprint_plan") or []),
        "current_sprint": current.get("sprint"),
        "current_sprint_status": current.get("status"),
        "revision": state.get("revision"),
        "pending_input": bool(state.get("pending_input")),
    }


def sprint_rows(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "sprint": s.get("sprint"),
            "kørsel": s.get("run"),
            "status": _icon(s.get("status")),
            "startet": (s.get("started_at") or "")[:19],
            "færdig": (s.get("finished_at") or "")[:19],
            "pakker": len(s.get("packages") or {}),
            "undtagelser": ", ".join(s.get("exceptions") or []),
            "gennemset af": s.get("reviewed_by") or "",
            "note": s.get("review_note") or "",
        }
        for s in state.get("sprints") or []
    ]


def package_rows(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for sprint in state.get("sprints") or []:
        for task_id, result in (sprint.get("packages") or {}).items():
            latest[task_id] = result
    rows = []
    for task_id, item in sorted(
        (state.get("packages") or {}).items(),
        key=lambda kv: (kv[1].get("sprint") or 0, kv[0]),
    ):
        result = latest.get(task_id) or {}
        delivered = item.get("delivered_by") or {}
        outcome = result.get("package_outcome") or {}
        rows.append(
            {
                "pakke": task_id,
                "sprint": item.get("sprint"),
                "type": item.get("task_type"),
                "status": _icon(item.get("status")),
                "leveret af": " · ".join(
                    str(v) for v in (delivered.get("brand"), delivered.get("tool")) if v
                ),
                "forsøg": len(result.get("attempts") or []),
                "årsag": result.get("reason") or outcome.get("reason") or "",
            }
        )
    return rows


def event_rows(
    events: Iterable[Mapping[str, Any]],
    *,
    levels: Sequence[str] = (),
    packages: Sequence[str] = (),
    kinds: Sequence[str] = (),
    text: str = "",
) -> list[dict[str, Any]]:
    needle = text.strip().lower()
    rows = []
    for e in events:
        if levels and e.get("level") not in levels:
            continue
        if packages and e.get("package") not in packages:
            continue
        if kinds and e.get("kind") not in kinds:
            continue
        if needle and needle not in f"{e.get('message')} {e.get('kind')}".lower():
            continue
        rows.append(
            {
                "#": e.get("event_id"),
                "tid": str(e.get("at") or "")[11:19],
                "niveau": LEVEL_ICONS.get(str(e.get("level")), "") or e.get("level"),
                "hændelse": e.get("kind"),
                "sprint": e.get("sprint"),
                "pakke": e.get("package") or "",
                "rolle": e.get("role") or "",
                "besked": e.get("message"),
            }
        )
    return rows


def control_matrix(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per package and attempt: the outcome of each control stage, in order."""
    rows: dict[tuple[Any, str, Any], dict[str, Any]] = {}
    attempt: dict[str, Any] = defaultdict(lambda: None)
    for e in events:
        package = e.get("package")
        if not package:
            continue
        data = e.get("data") or {}
        if e.get("kind") == "coder_started":
            attempt[package] = data.get("attempt")
        if e.get("kind") != "control_stage" or data.get("stage") not in STAGES:
            continue
        key = (e.get("sprint"), package, attempt[package])
        row = rows.setdefault(
            key,
            {
                "sprint": e.get("sprint"),
                "pakke": package,
                "forsøg": attempt[package],
                **{STAGE_LABELS[s]: "" for s in STAGES},
                "fund": 0,
            },
        )
        status = data.get("status")
        row[STAGE_LABELS[data["stage"]]] = "✅" if status == "passed" else "❌"
        row["fund"] += len(data.get("findings") or [])
    return list(rows.values())


def findings_of(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for e in events:
        data = e.get("data") or {}
        if e.get("kind") not in {"control_stage", "milestone_stage"}:
            continue
        for finding in list(data.get("findings") or []) + list(
            data.get("open_findings") or []
        ):
            rows.append(
                {
                    "#": e.get("event_id"),
                    "pakke": e.get("package") or "(milestone)",
                    "led": data.get("stage"),
                    "rolle": e.get("role") or finding.get("source") or "",
                    "alvor": finding.get("severity"),
                    "årsag": finding.get("cause") or "",
                    "mål": finding.get("target") or "",
                    "fund": finding.get("issue") or finding.get("code") or "",
                }
            )
    return rows


def references_in(event: Mapping[str, Any]) -> list[str]:
    """Agent log references an event points at (the coder's and reviewers')."""
    data = event.get("data") or {}
    found = []

    def visit(value: Any) -> None:
        if isinstance(value, str) and value.startswith("sha256:") and len(value) == 71:
            found.append(value)
        elif isinstance(value, Mapping):
            for v in value.values():
                visit(v)
        elif isinstance(value, list):
            for v in value:
                visit(v)

    visit(data)
    return list(dict.fromkeys(found))


def agent_log_sections(entry: Mapping[str, Any]) -> dict[str, Any]:
    agent = entry.get("agent") or {}
    stream = entry.get("stream") or []
    return {
        "header": {
            "rolle": entry.get("role"),
            "pakke": entry.get("work_package"),
            "forsøg": entry.get("attempt"),
            "værktøj": agent.get("tool"),
            "producent": agent.get("brand"),
            "model": agent.get("model"),
            "status": entry.get("status"),
            "årsag": entry.get("reason"),
            "exit": entry.get("exit_code"),
            "start": entry.get("started_at"),
            "slut": entry.get("finished_at"),
        },
        "prompt": entry.get("prompt") or "",
        "context_packet": entry.get("context_packet"),
        "stream": stream,
        "stream_lines": len(stream),
        "diff": entry.get("diff") or "",
        "stderr": entry.get("stderr") or "",
    }


def milestone_review_rows(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    review = state.get("milestone_review") or {}
    return [
        {
            "led": name,
            "status": _icon(stage.get("status")),
            "åbne fund": len(stage.get("open_findings") or []),
            "årsag": stage.get("reason") or "",
        }
        for name, stage in (review.get("stages") or {}).items()
        if isinstance(stage, Mapping)
    ]


# --------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------- #
def render_factory_run(client: Any, organization_id: str) -> None:
    import streamlit as st

    from dashboard.api_client import DORAPIError

    try:
        milestones = list_milestones(client, organization_id)
    except DORAPIError as exc:
        st.error(f"Milestones kunne ikke hentes: {exc}")
        return
    if not milestones:
        st.info(
            "Ingen milestone er registreret i DOR endnu. Den vises her, når en "
            "registreret arbejder har kørt `first_run start` (se docs/plan/FOERSTE_GENNEMLOEB.md)."
        )
        return
    labels = [
        f"{m['milestone_id']} · {m['status']} · {m['updated_at'][:16]}"
        for m in milestones
    ]
    index = st.selectbox(
        "Milestone",
        range(len(milestones)),
        format_func=labels.__getitem__,
        key="run_milestone",
    )
    milestone_id = milestones[index]["milestone_id"]
    live = st.toggle("Følg live (opdaterer hvert 5. sekund)", key="run_live")

    @st.fragment(run_every=5 if live else None)
    def body() -> None:
        try:
            state = milestone_state(client, organization_id, milestone_id)
            events = fetch_events(client, organization_id, milestone_id)
        except DORAPIError as exc:
            st.error(f"Kørslen kunne ikke hentes: {exc}")
            return
        _render_body(st, client, organization_id, state, events)

    body()


def _render_body(st, client, organization_id, state, events) -> None:
    summary = overview(state)
    cols = st.columns(5)
    cols[0].metric("Status", summary["status"] or "—")
    cols[1].metric(
        "Pakker flettet", f"{summary['packages_merged']}/{summary['packages_total']}"
    )
    cols[2].metric(
        "Sprint",
        f"{summary['current_sprint'] or '—'}/{summary['sprints_planned']}",
        summary["current_sprint_status"] or None,
        delta_color="off",
    )
    errors = sum(1 for e in events if e.get("level") == "error")
    warnings = sum(1 for e in events if e.get("level") == "warning")
    cols[3].metric("Advarsler", warnings)
    cols[4].metric("Fejl", errors)
    if summary["pending_input"]:
        st.warning(
            "En godkendt ændring af kravspec eller kontrakter venter på næste sprintstart."
        )
    if events:
        last = events[-1]
        st.caption(
            f"Seneste hændelse #{last['event_id']} kl. {str(last['at'])[11:19]}: {last['message']}"
        )

    log_tab, packages_tab, control_tab, findings_tab, milestone_tab = st.tabs(
        ["Kørselslog", "Sprints og pakker", "Kontroller", "Fund", "Afslutning"]
    )
    with log_tab:
        _render_log(st, client, organization_id, events)
    with packages_tab:
        st.subheader("Sprints")
        st.dataframe(sprint_rows(state), hide_index=True, use_container_width=True)
        st.subheader("Pakker")
        st.dataframe(package_rows(state), hide_index=True, use_container_width=True)
    with control_tab:
        st.caption(
            "Hver række er ét forsøg på en pakke: hvilke kontrolled der bestod, i rækkefølge."
        )
        st.dataframe(control_matrix(events), hide_index=True, use_container_width=True)
    with findings_tab:
        rows = findings_of(events)
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True)
        else:
            st.info("Ingen fund registreret.")
    with milestone_tab:
        rows = milestone_review_rows(state)
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True)
            stats = (state.get("milestone_review") or {}).get("statistics")
            if stats:
                with st.expander("Statistik"):
                    st.json(stats)
        else:
            st.info("Milestonen er ikke afsluttet endnu.")


def _render_log(st, client, organization_id, events) -> None:
    from dashboard.api_client import DORAPIError

    packages = sorted({e["package"] for e in events if e.get("package")})
    kinds = sorted({e["kind"] for e in events})
    c1, c2, c3, c4 = st.columns([1, 2, 2, 2])
    levels = c1.multiselect("Niveau", ["info", "warning", "error"], key="run_levels")
    chosen_packages = c2.multiselect("Pakke", packages, key="run_packages")
    chosen_kinds = c3.multiselect("Hændelse", kinds, key="run_kinds")
    text = c4.text_input("Søg i beskeder", key="run_text")
    rows = event_rows(
        events, levels=levels, packages=chosen_packages, kinds=chosen_kinds, text=text
    )
    st.caption(f"{len(rows)} af {len(events)} hændelser")
    st.dataframe(rows, hide_index=True, use_container_width=True, height=420)

    if not rows:
        return
    by_id = {e["event_id"]: e for e in events}
    chosen = st.selectbox(
        "Detaljer for hændelse",
        [r["#"] for r in reversed(rows)],
        format_func=lambda i: f"#{i} {by_id[i]['kind']} — {by_id[i]['message'][:80]}",
        key="run_event",
    )
    event = by_id[chosen]
    with st.expander("Hændelsens data", expanded=True):
        st.json(event.get("data") or {})
    for reference in references_in(event):
        if st.button(
            f"Vis agentlog {reference[:19]}…", key=f"log-{chosen}-{reference}"
        ):
            try:
                _render_agent_log(st, agent_log(client, organization_id, reference))
            except (DORAPIError, FactoryRunViewError) as exc:
                st.error(f"Agentloggen kunne ikke hentes: {exc}")


def _render_agent_log(st, entry: Mapping[str, Any]) -> None:
    sections = agent_log_sections(entry)
    st.table([{k: v for k, v in sections["header"].items() if v not in (None, "")}])
    with st.expander("Prompt"):
        st.code(sections["prompt"], language="markdown")
    with st.expander(f"Agentens forløb ({sections['stream_lines']} linjer)"):
        st.json(sections["stream"])
    with st.expander("Diff", expanded=True):
        st.code(sections["diff"] or "(ingen ændringer)", language="diff")
    if sections["stderr"]:
        with st.expander("stderr"):
            st.code(sections["stderr"])
    if sections["context_packet"]:
        with st.expander("Kontekstpakke"):
            st.json(sections["context_packet"])
