"""Fabrik → Kørsel: what a milestone run is doing, for the board.

Reads the milestone state, the run log and the agent logs that the factory
worker records in DOR (``/api/v1/factory/...``). The view shows; it decides
nothing. The pure functions below build what is shown and are tested on
their own; ``render_factory_run`` draws them.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LEVEL_ICONS = {"debug": "·", "info": "ℹ️", "warning": "⚠️", "error": "⛔"}
STATUS_ICONS = {
    "merged": "✅",
    "passed": "✅",
    "delivered": "✅",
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


def fetch_run_timeline(
    client: Any, organization_id: str, milestone_id: str
) -> list[dict[str, Any]]:
    return list(
        client.get(
            f"{_base(organization_id)}/milestones/{milestone_id}/run-timeline"
        ).get("attempts")
        or []
    )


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



def tool_call_rows(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Correlate tool invocations with their recorded results in an agent stream.

    Claude stream-json uses tool_use.id / tool_result.tool_use_id. Codex JSONL
    uses item.started / item.completed with item.id. Unknown or malformed
    records are ignored; an invocation without a recorded result is explicit.
    """
    stream = entry.get("stream") or []
    tool = str((entry.get("agent") or {}).get("tool") or "")
    rows: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    def add_call(call_id: Any, name: Any, inputs: Any, *, source: str) -> None:
        key = str(call_id) if call_id is not None else None
        row = {
            "id": key,
            "tool": str(name or "unknown tool"),
            "input": inputs,
            "output": None,
            "status": "missing_result",
            "exit_code": None,
            "source": source,
        }
        rows.append(row)
        if key:
            by_id[key] = row

    for raw in stream:
        if isinstance(raw, Mapping):
            event = raw
        elif isinstance(raw, str):
            try:
                event = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
        else:
            continue
        if not isinstance(event, Mapping):
            continue

        if tool == "claude-code":
            event_type = event.get("type")
            message = event.get("message")
            message = message if isinstance(message, Mapping) else {}
            content = message.get("content", event.get("content"))
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                if event_type == "assistant" and part.get("type") == "tool_use":
                    add_call(
                        part.get("id"), part.get("name"), part.get("input"),
                        source="claude",
                    )
                elif event_type == "user" and part.get("type") == "tool_result":
                    call_id = part.get("tool_use_id")
                    row = by_id.get(str(call_id)) if call_id is not None else None
                    result = part.get("content")
                    if row is None:
                        rows.append({
                            "id": str(call_id) if call_id is not None else None,
                            "tool": "unknown tool",
                            "input": None,
                            "output": result,
                            "status": "orphan_result",
                            "exit_code": None,
                            "source": "claude",
                        })
                    else:
                        row["output"] = result
                        row["status"] = (
                            "failed" if part.get("is_error") else "completed"
                        )
            continue

        if tool == "codex":
            event_type = event.get("type")
            if event_type not in {"item.started", "item.completed"}:
                continue
            item = event.get("item")
            if not isinstance(item, Mapping):
                continue
            item_type = str(item.get("type") or "")
            if item_type in {"agent_message", "reasoning", "message"}:
                continue
            item_id = item.get("id")
            key = str(item_id) if item_id is not None else None
            row = by_id.get(key) if key else None
            if row is None:
                add_call(
                    item_id, item_type or "unknown tool",
                    item.get("command") or item.get("arguments") or item.get("query"),
                    source="codex",
                )
                row = rows[-1]
            if event_type == "item.completed":
                row["output"] = (
                    item.get("aggregated_output")
                    if item.get("aggregated_output") is not None
                    else item.get("output", item.get("content"))
                )
                row["exit_code"] = item.get("exit_code")
                row["status"] = (
                    "failed"
                    if item.get("exit_code") not in (None, 0)
                    or item.get("status") in {"failed", "error"}
                    else "completed"
                )

    return rows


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
# The board's decisions
# --------------------------------------------------------------------- #
OPEN = ("pending", "running")
REVIEWABLE = ("awaiting_review", "exception")


def list_commands(
    client: Any, organization_id: str, milestone_id: str
) -> list[dict[str, Any]]:
    return list(
        client.get(f"{_base(organization_id)}/milestones/{milestone_id}/commands").get(
            "commands"
        )
        or []
    )


def request_command(
    client: Any, organization_id: str, milestone_id: str, kind: str, **payload: Any
) -> dict[str, Any]:
    return client.post(
        f"{_base(organization_id)}/milestones/{milestone_id}/commands",
        json={"kind": kind, **{k: v for k, v in payload.items() if v is not None}},
    )


def next_sprint(state: Mapping[str, Any]) -> int | None:
    """The sprint whose packages come next: the earliest with work not merged."""
    open_sprints = [
        int(p["sprint"])
        for p in (state.get("packages") or {}).values()
        if p.get("status") != "merged" and p.get("sprint") is not None
    ]
    return min(open_sprints) if open_sprints else None


def available_actions(
    state: Mapping[str, Any], commands: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """What the board can decide now, and what it is waiting for."""
    waiting = next((c for c in commands if c.get("status") in OPEN), None)
    if waiting is not None:
        return {"waiting": waiting, "actions": []}
    status = state.get("status")
    sprints = list(state.get("sprints") or [])
    last = sprints[-1] if sprints else None
    actions: list[dict[str, Any]] = []
    if status == "awaiting_approval":
        actions.append({"kind": "approve", "label": "Godkend milestonen"})
    elif status == "approved":
        actions.append({"kind": "merge", "label": "Flet til main"})
    elif status == "running":
        if last and last.get("status") in REVIEWABLE:
            actions.append(
                {
                    "kind": "review_sprint",
                    "sprint": last["sprint"],
                    "label": f"Gennemse sprint {last['sprint']}",
                }
            )
        elif not last or last.get("status") in {"approved", "corrected", "discarded"}:
            upcoming = next_sprint(state)
            if upcoming is not None:
                actions.append(
                    {
                        "kind": "run_sprint",
                        "sprint": upcoming,
                        "label": f"Kør sprint {upcoming}",
                    }
                )
            else:
                actions.append({"kind": "finish", "label": "Afslut milestonen"})
    return {"waiting": None, "actions": actions}


def command_rows(commands: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    labels = {
        "start": "Start milestonen",
        "merge": "Flet til main",
        "run_sprint": "Kør sprint",
        "review_sprint": "Gennemse sprint",
        "finish": "Afslut milestonen",
        "approve": "Godkend milestonen",
        "take_change": "Tag ændringen i brug",
    }
    return [
        {
            "bestilt": str(c.get("requested_at") or "")[:19],
            "af": c.get("requested_by"),
            "kommando": labels.get(c.get("kind"), c.get("kind")),
            "sprint": (c.get("payload") or {}).get("sprint"),
            "beslutning": (c.get("payload") or {}).get("decision") or "",
            "status": _icon(
                {"done": "passed", "pending": "pending", "running": "running"}.get(
                    c.get("status"), c.get("status")
                )
            ),
            "udfald": c.get("outcome") or "",
        }
        for c in commands
    ]


def command_feed_rows(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    from execution.command_feed import command_feed

    rows = []
    for row in command_feed(events):
        rows.append(
            {
                "slags": {"agent": "Agent", "test": "Test", "suite": "Testsuite"}.get(
                    row["kind"], row["kind"]
                ),
                "kommando": row["command"] or "—",
                "agent": row["agent"] or "",
                "status": _icon(row["status"]) if row["status"] != "running" else "▶️ running",
                "startet": (row["started_at"] or "")[:19],
                "færdig": (row["finished_at"] or "")[:19],
                "sek": row["duration_seconds"],
                "exit": row["exit_code"] if row["exit_code"] is not None else "",
            }
        )
    return rows


def _mb(value: Any, source: str = "kib") -> float | None:
    """KiB or bytes to MB, one decimal; nothing observed stays blank."""
    if value is None:
        return None
    scale = 1024 if source == "kib" else 1024 * 1024
    return round(float(value) / scale, 1)


def run_timeline_rows(attempts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for a in attempts:
        tests = a.get("tests") or {}
        test_status = tests.get("status")
        reason = a.get("reason") or tests.get("reason") or a.get("decision_reason") or ""
        agent = a.get("agent")
        model = a.get("model")
        rows.append(
            {
                "pakke": a.get("package"),
                "sprint": a.get("sprint"),
                "forsøg": a.get("attempt"),
                "slags": a.get("attempt_kind") or "",
                "agent": " · ".join(str(v) for v in (agent, model) if v),
                "status": _icon(a.get("status")) if a.get("status") else "⏳ åben",
                "tests": test_status or "",
                "tests sek": tests.get("duration_seconds"),
                "kode sek": a.get("coder_seconds"),
                "cpu sek": (a.get("resources") or {}).get("cpu_seconds"),
                "maks ram MB": _mb((a.get("resources") or {}).get("max_rss_kb")),
                "disk MB": _mb(
                    (a.get("resources") or {}).get("disk_bytes"), source="bytes"
                ),
                "branch": a.get("branch") or "",
                "head": (a.get("head_sha") or "")[:12],
                "afgørelse": a.get("decision") or "",
                "årsag": reason,
            }
        )
    return rows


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
    _render_start(st, client, organization_id, milestones)
    if not milestones:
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
            commands = list_commands(client, organization_id, milestone_id)
            timeline = fetch_run_timeline(client, organization_id, milestone_id)
        except DORAPIError as exc:
            st.error(f"Kørslen kunne ikke hentes: {exc}")
            return
        _render_body(
            st, client, organization_id, state, events, commands, timeline,
            milestone_id=milestone_id,
        )

    body()


def _render_body(
    st, client, organization_id, state, events, commands=(), timeline=(),
    milestone_id: str = "",
) -> None:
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

    _render_decisions(st, client, organization_id, state, list(commands))

    from dashboard.incident_chain import render_incident_chain

    log_tab, packages_tab, attempts_tab, feed_tab, control_tab, findings_tab, incidents_tab, milestone_tab, commands_tab = (
        st.tabs(
            [
                "Kørselslog",
                "Sprints og pakker",
                "Botforsøg",
                "Kommandofeed",
                "Kontroller",
                "Fund",
                "Hændelser og reparation",
                "Afslutning",
                "Beslutninger",
            ]
        )
    )
    with attempts_tab:
        st.caption(
            "Hver række er ét botforsøg: hvad der kørte, hvor længe, med hvilket "
            "testresultat, på hvilken branch — og afgørelsen."
        )
        rows = run_timeline_rows(timeline)
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True)
        else:
            st.info("Ingen botforsøg registreret endnu.")
    with commands_tab:
        if commands:
            st.dataframe(
                command_rows(commands), hide_index=True, use_container_width=True
            )
        else:
            st.info("Ingen beslutninger eller kommandoer endnu.")
    with log_tab:
        _render_log(st, client, organization_id, events)
    with packages_tab:
        st.subheader("Sprints")
        st.dataframe(sprint_rows(state), hide_index=True, use_container_width=True)
        st.subheader("Pakker")
        st.dataframe(package_rows(state), hide_index=True, use_container_width=True)
    with feed_tab:
        st.caption(
            "Hver række er én udført kommando i denne kørsel — agenten, testkommandoen og "
            "testsuiten — med start, varighed og exit. En kommando uden afslutning vises som running."
        )
        rows = command_feed_rows(events)
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True)
        else:
            st.info("Ingen kommandoer udført endnu.")
        _render_step_inspector(st, client, organization_id, events)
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
    with incidents_tab:
        render_incident_chain(st, client, organization_id, milestone_id)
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


def _render_step_evidence(st, data: Mapping[str, Any]) -> None:
    """Render only execution evidence that the event actually contains."""
    import shlex

    command = data.get("command") or data.get("argv")
    if command:
        rendered = shlex.join([str(part) for part in command]) if isinstance(command, (list, tuple)) else str(command)
        st.markdown("**Kommando**")
        st.code(rendered, language="bash")

    for key, label in (
        ("input", "Input"),
        ("prompt", "Prompt"),
        ("stdout", "stdout"),
        ("stderr", "stderr"),
        ("output", "Output (samlet/adapterleveret)"),
    ):
        value = data.get(key)
        if value not in (None, "", [], {}):
            with st.expander(label, expanded=key in {"stdout", "stderr", "output"}):
                if isinstance(value, (dict, list)):
                    st.json(value)
                else:
                    st.code(str(value))

    metadata = {
        label: data[key]
        for key, label in (
            ("status", "Status"),
            ("exit_code", "Exitkode"),
            ("duration_seconds", "Varighed (sek.)"),
            ("sandbox", "Sandbox"),
        )
        if data.get(key) is not None
    }
    if metadata:
        st.table([metadata])


def _render_step_inspector(st, client, organization_id, events) -> None:
    """Inspect one recorded step, including its raw payload and linked agent logs.

    This deliberately displays the stored evidence verbatim. It does not infer
    missing command output or turn an event summary into a fabricated transcript.
    """
    from dashboard.api_client import DORAPIError

    inspectable = [
        event for event in events
        if event.get("event_id") is not None
    ]
    if not inspectable:
        return

    st.subheader("Trin-inspektør")
    st.caption(
        "Vælg et konkret trin for at se de registrerede input, kommandoer, "
        "svar, output og kontrolresultater. Data vises, som de er gemt."
    )
    by_id = {event["event_id"]: event for event in inspectable}
    selected = st.selectbox(
        "Vælg trin",
        [event["event_id"] for event in reversed(inspectable)],
        format_func=lambda event_id: (
            f"#{event_id} · {str(by_id[event_id].get('at') or '')[11:19]} · "
            f"{by_id[event_id].get('kind', 'event')} · "
            f"{str(by_id[event_id].get('message') or '')[:90]}"
        ),
        key="run_step_inspector_event",
    )
    event = by_id[selected]
    st.write(
        {
            "tid": event.get("at"),
            "hændelse": event.get("kind"),
            "niveau": event.get("level"),
            "sprint": event.get("sprint"),
            "pakke": event.get("package"),
            "rolle": event.get("role"),
            "besked": event.get("message"),
        }
    )
    data = event.get("data") or {}
    _render_step_evidence(st, data)
    with st.expander("Alle registrerede hændelsesdata (rå JSON)"):
        st.json(data)

    references = references_in(event)
    for index, reference in enumerate(references):
        if st.button(
            f"Åbn agentens fulde log {reference[:19]}…",
            key=f"step-agent-log-{selected}-{index}",
        ):
            try:
                _render_agent_log(st, agent_log(client, organization_id, reference))
            except (DORAPIError, FactoryRunViewError) as exc:
                st.error(f"Agentloggen kunne ikke hentes: {exc}")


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
    execution = entry.get("execution") or {}
    command = entry.get("command") or {}
    if command or execution:
        with st.expander("Kommando og eksekveringsresultat", expanded=True):
            argv = command.get("argv") or execution.get("argv")
            if argv:
                st.code(" ".join(str(part) for part in argv), language="bash")
            st.json({
                key: value
                for key, value in {
                    "værktøj": command.get("tool"),
                    "exitkode": entry.get("exit_code", execution.get("exit_code")),
                    "varighed_sekunder": entry.get("duration_seconds", execution.get("duration_seconds")),
                    "timeout": entry.get("timed_out", execution.get("timed_out")),
                    "timeout_grænse_sekunder": command.get("timeout_seconds", execution.get("timeout_seconds")),
                    "arbejdsmappe": command.get("cwd"),
                }.items()
                if value is not None
            })
    if entry.get("stdout"):
        with st.expander("stdout (rå tekst)"):
            st.code(entry["stdout"])
    tool_rows = tool_call_rows(entry)
    if tool_rows:
        with st.expander(
            f"Værktøjskald og resultater ({len(tool_rows)})", expanded=True
        ):
            st.dataframe(tool_rows, hide_index=True, use_container_width=True)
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


def _render_decisions(st, client, organization_id, state, commands) -> None:
    from dashboard.api_client import DORAPIError

    options = available_actions(state, commands)
    waiting = options["waiting"]
    with st.container(border=True):
        st.markdown("**Styregruppens næste skridt**")
        if waiting:
            verb = "kører" if waiting["status"] == "running" else "venter på arbejderen"
            st.info(
                f"{command_rows([waiting])[0]['kommando']} "
                f"{(waiting.get('payload') or {}).get('sprint') or ''} "
                f"(bestilt af {waiting['requested_by']}) {verb}. "
                "Arbejderen skal køre `first_run follow` på arbejdermaskinen."
            )
            return
        if not options["actions"]:
            st.caption(f"Intet at beslutte nu (milestonen er {state.get('status')}).")
            return
        milestone_id = state["milestone_id"]
        for action in options["actions"]:
            key = f"{milestone_id}-{action['kind']}-{action.get('sprint')}"
            try:
                if action["kind"] == "review_sprint":
                    decision = st.radio(
                        action["label"],
                        ["approved", "corrected", "discarded"],
                        format_func={
                            "approved": "Godkend",
                            "corrected": "Godkend med rettelse (afvigelser bliver nyt arbejde)",
                            "discarded": "Kassér sprinten (rul tilbage til sprintstart)",
                        }.__getitem__,
                        key=f"decision-{key}",
                        horizontal=True,
                    )
                    note = st.text_input("Note", key=f"note-{key}")
                    if st.button(
                        "Registrér beslutningen", key=f"go-{key}", type="primary"
                    ):
                        request_command(
                            client,
                            organization_id,
                            milestone_id,
                            "review_sprint",
                            sprint=action["sprint"],
                            decision=decision,
                            note=note,
                        )
                        st.success(
                            "Beslutningen er registreret; arbejderen udfører den."
                        )
                        st.rerun()
                elif st.button(action["label"], key=f"go-{key}", type="primary"):
                    request_command(
                        client,
                        organization_id,
                        milestone_id,
                        action["kind"],
                        sprint=action.get("sprint"),
                    )
                    st.success("Bestilt; arbejderen går i gang.")
                    st.rerun()
            except DORAPIError as exc:
                if exc.status_code == 403:
                    st.error("Kun en administrator i organisationen kan beslutte her.")
                else:
                    st.error(f"Beslutningen blev ikke registreret: {exc}")


def startable(
    pipelines: Sequence[Any],
    statuses: Mapping[str, Mapping[str, Any]],
    started: set[str],
) -> list[dict[str, Any]]:
    """Pipelines at the contracts gate whose milestone has not been started."""
    rows = []
    for pipeline in pipelines:
        if pipeline.state != "contracts_approved":
            continue
        plan = ((statuses.get(pipeline.workflow_id) or {}).get("context") or {}).get(
            "work_plan"
        ) or {}
        milestone_id = plan.get("milestone_id")
        if milestone_id and milestone_id not in started:
            rows.append(
                {
                    "workflow_id": pipeline.workflow_id,
                    "project": pipeline.project_name,
                    "milestone_id": milestone_id,
                    "sprints": len(
                        plan.get("sprints") or plan.get("sprint_plan") or []
                    ),
                }
            )
    return rows


def change_offers(
    pipelines: Sequence[Any],
    statuses: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Change pipelines whose plan a running milestone can take in (decision 49).

    A pipeline at contracts_approved with a plan for a running milestone that
    is not the pipeline the milestone runs on, and not already waiting.
    """
    rows = []
    for pipeline in pipelines:
        if pipeline.state != "contracts_approved":
            continue
        plan = ((statuses.get(pipeline.workflow_id) or {}).get("context") or {}).get("work_plan") or {}
        state = states.get(str(plan.get("milestone_id")))
        if not state or state.get("status") != "running":
            continue
        if pipeline.workflow_id == state.get("workflow_id") or state.get("pending_input"):
            continue
        if plan.get("fingerprint") == state.get("work_plan_fingerprint"):
            continue
        rows.append(
            {
                "workflow_id": pipeline.workflow_id,
                "project": pipeline.project_name,
                "milestone_id": plan["milestone_id"],
                "packages": len(plan.get("packages") or []),
            }
        )
    return rows


def _render_start(st, client, organization_id, milestones) -> None:
    from dashboard.api_client import DORAPIError
    from dashboard.factory_console import FactoryConsoleError, list_pipelines

    try:
        pipelines = list_pipelines(client, organization_id)
        statuses = {
            p.workflow_id: client.get(f"/pipeline/{p.workflow_id}")
            for p in pipelines
            if p.state == "contracts_approved"
        }
    except (DORAPIError, FactoryConsoleError):
        pipelines, statuses = [], {}
    ready = startable(pipelines, statuses, {m["milestone_id"] for m in milestones})
    running = {}
    for milestone in milestones:
        if milestone.get("status") == "running":
            try:
                running[milestone["milestone_id"]] = client.get(
                    f"{_base(organization_id)}/milestones/{milestone['milestone_id']}"
                )
            except DORAPIError:
                continue
    for row in change_offers(pipelines, statuses, running):
        with st.container(border=True):
            st.markdown(
                f"**{row['project'] or row['workflow_id']}**: en godkendt ændring har en ny "
                f"arbejdsplan ({row['packages']} pakker) til milestone {row['milestone_id']}. "
                "Den gælder fra næste sprintstart: uberørte, flettede pakker beholdes, "
                "ændrede bygges om, nye tilføjes, og overflødige annulleres."
            )
            if st.button(
                f"Tag ændringen i brug i {row['milestone_id']}",
                key=f"change-{row['workflow_id']}",
                type="primary",
            ):
                try:
                    request_command(
                        client,
                        organization_id,
                        row["milestone_id"],
                        "take_change",
                        workflow_id=row["workflow_id"],
                    )
                    st.success("Bestilt; arbejderen registrerer ændringen.")
                except DORAPIError as exc:
                    st.error(f"Ændringen blev ikke bestilt: {exc}")
    if not ready and not milestones:
        st.info(
            "Ingen milestone endnu. Når en pipeline har godkendte kontrakter, kan "
            "milestonen startes her."
        )
        return
    for row in ready:
        with st.container(border=True):
            st.markdown(
                f"**{row['project'] or row['workflow_id']}** har godkendte kontrakter: "
                f"milestone {row['milestone_id']} kan startes."
            )
            mode = st.radio(
                "Gennemsyn",
                ["daily", "exceptions"],
                format_func={
                    "daily": "Hver sprint gennemses",
                    "exceptions": "Kun sprints med undtagelser gennemses",
                }.__getitem__,
                horizontal=True,
                key=f"mode-{row['workflow_id']}",
            )
            if st.button(
                f"Start milestone {row['milestone_id']}",
                key=f"start-{row['workflow_id']}",
                type="primary",
            ):
                try:
                    request_command(
                        client,
                        organization_id,
                        row["milestone_id"],
                        "start",
                        workflow_id=row["workflow_id"],
                        review_mode=mode,
                    )
                    st.success("Bestilt; arbejderen starter milestonen.")
                except DORAPIError as exc:
                    st.error(
                        "Kun en administrator kan starte en milestone."
                        if exc.status_code == 403
                        else f"Milestonen blev ikke startet: {exc}"
                    )
