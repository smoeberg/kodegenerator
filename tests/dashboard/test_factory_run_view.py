"""Fabrik → Kørsel: the board sees the milestone, the run log and the agent logs."""

from __future__ import annotations

import hashlib
import json

import pytest

from dashboard.factory_run_view import (
    FactoryRunViewError,
    agent_log,
    agent_log_sections,
    control_matrix,
    event_rows,
    fetch_events,
    findings_of,
    milestone_review_rows,
    overview,
    package_rows,
    references_in,
    sprint_rows,
)
from execution.factory_events import record

REF = "sha256:" + hashlib.sha256(b"log").hexdigest()

STATE = {
    "milestone_id": "M1",
    "status": "running",
    "branch": "milestone/M1",
    "review_mode": "daily",
    "revision": 7,
    "sprint_plan": [{"sprint": 1}, {"sprint": 2}],
    "packages": {
        "contract-foundation": {
            "status": "merged",
            "sprint": 1,
            "task_type": "contract_foundation",
            "delivered_by": {"brand": "anthropic", "tool": "claude-code"},
        },
        "module-rules": {"status": "escalated", "sprint": 2, "task_type": "module"},
    },
    "sprints": [
        {
            "sprint": 1,
            "run": 1,
            "status": "approved",
            "started_at": "2026-12-01T09:00:00+00:00",
            "finished_at": "2026-12-01T09:20:00+00:00",
            "packages": {"contract-foundation": {"status": "merged", "attempts": [{}]}},
            "exceptions": [],
            "reviewed_by": "soren",
        },
        {
            "sprint": 2,
            "run": 1,
            "status": "awaiting_review",
            "packages": {
                "module-rules": {
                    "status": "escalated",
                    "attempts": [{}, {}, {}],
                    "reason": "two rework rounds did not help",
                }
            },
            "exceptions": ["module-rules"],
        },
    ],
    "milestone_review": {
        "stages": {
            "level2": {"status": "passed"},
            "architecture": {
                "status": "failed",
                "open_findings": [{"issue": "x"}],
                "reason": "layering",
            },
        }
    },
}


def events() -> list[dict]:
    rows = [
        record("sprint_started", "Sprint 2 startet", milestone_id="M1", sprint=2),
        record(
            "coder_started",
            "Forsøg 1",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            attempt=1,
        ),
        record(
            "coder_finished",
            "Forsøg 1: delivered",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            attempt=1,
            log_reference=REF,
        ),
        record(
            "control_stage",
            "Faktakontrol: bestået",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            stage="fact_check",
            status="passed",
        ),
        record(
            "control_stage",
            "level1: 1 åbne fund",
            level="warning",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            role="code_auditor",
            stage="level1",
            status="failed",
            findings=[
                {
                    "id": "F1",
                    "severity": "blocking",
                    "target": "src/a.py",
                    "issue": "untested branch",
                    "cause": "code",
                }
            ],
        ),
        record(
            "coder_started",
            "Forsøg 2",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            attempt=2,
        ),
        record(
            "control_stage",
            "Faktakontrol: bestået",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
            stage="fact_check",
            status="passed",
        ),
        record(
            "error",
            "Pakken stoppede",
            level="error",
            milestone_id="M1",
            sprint=2,
            package="module-rules",
        ),
    ]
    return [{**e, "event_id": i + 1} for i, e in enumerate(rows)]


def test_overview_sprints_and_packages_show_where_the_milestone_stands() -> None:
    summary = overview(STATE)
    assert (summary["packages_merged"], summary["packages_total"]) == (1, 2)
    assert (summary["current_sprint"], summary["current_sprint_status"]) == (
        2,
        "awaiting_review",
    )
    sprints = sprint_rows(STATE)
    assert sprints[0]["gennemset af"] == "soren"
    assert sprints[1]["undtagelser"] == "module-rules"
    packages = {r["pakke"]: r for r in package_rows(STATE)}
    assert packages["contract-foundation"]["leveret af"] == "anthropic · claude-code"
    assert packages["module-rules"]["forsøg"] == 3
    assert "rework" in packages["module-rules"]["årsag"]
    review = {r["led"]: r for r in milestone_review_rows(STATE)}
    assert review["architecture"]["åbne fund"] == 1


def test_the_log_filters_by_level_package_kind_and_text() -> None:
    log = events()
    assert len(event_rows(log)) == 8
    assert [r["hændelse"] for r in event_rows(log, levels=["warning", "error"])] == [
        "control_stage",
        "error",
    ]
    assert len(event_rows(log, packages=["module-rules"])) == 7
    assert [r["#"] for r in event_rows(log, kinds=["coder_started"])] == [2, 6]
    assert [r["#"] for r in event_rows(log, text="BESTÅET")] == [4, 7]


def test_control_matrix_and_findings_follow_each_attempt() -> None:
    matrix = control_matrix(events())
    assert [
        (r["forsøg"], r["Faktakontrol"], r["Niveau 1"], r["fund"]) for r in matrix
    ] == [
        (1, "✅", "❌", 1),
        (2, "✅", "", 0),
    ]
    found = findings_of(events())
    assert found == [
        {
            "#": 5,
            "pakke": "module-rules",
            "led": "level1",
            "rolle": "code_auditor",
            "alvor": "blocking",
            "årsag": "code",
            "mål": "src/a.py",
            "fund": "untested branch",
        }
    ]


def test_events_point_at_their_agent_logs() -> None:
    by_id = {e["event_id"]: e for e in events()}
    assert references_in(by_id[3]) == [REF]
    assert references_in(by_id[2]) == []
    assert references_in({"data": {"jobs": [{"log_reference": REF}, {"x": REF}]}}) == [
        REF
    ]


class FakeClient:
    def __init__(self, pages=None, log=None):
        self.pages = list(pages or [])
        self.log = log
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        if "/agent-logs/" in path:
            return self.log
        return self.pages.pop(0)


def test_fetch_events_pages_until_the_log_is_read() -> None:
    first = [{"event_id": i} for i in range(1, 2001)]
    client = FakeClient(
        pages=[
            {"events": first, "last_id": 2000},
            {"events": [{"event_id": 2001}], "last_id": 2001},
        ]
    )
    got = fetch_events(client, "org-a", "M1")
    assert len(got) == 2001
    assert client.calls[1] == (
        "/api/v1/factory/organizations/org-a/milestones/M1/events",
        {"after_id": 2000, "limit": 2000},
    )


def test_agent_log_view_shows_prompt_stream_and_diff() -> None:
    entry = {
        "role": "coder",
        "work_package": "module-rules",
        "attempt": 2,
        "agent": {"tool": "codex", "brand": "openai", "model": "gpt-x"},
        "prompt": "Build it",
        "stream": [{"type": "turn.completed"}],
        "diff": "+x = 1",
        "exit_code": 0,
        "status": "delivered",
    }
    client = FakeClient(log=entry)
    shown = agent_log_sections(agent_log(client, "org-a", REF))
    assert shown["header"]["model"] == "gpt-x"
    assert (shown["prompt"], shown["diff"], shown["stream_lines"]) == (
        "Build it",
        "+x = 1",
        1,
    )
    assert client.calls[0][0].endswith(REF.split(":")[1])
    with pytest.raises(FactoryRunViewError):
        agent_log(client, "org-a", "../../etc")


def test_the_page_renders_a_run(monkeypatch) -> None:
    from streamlit.testing.v1 import AppTest

    payload = json.dumps({"state": STATE, "events": events()})

    def page(payload: str) -> None:
        import json

        from dashboard.factory_run_view import render_factory_run

        data = json.loads(payload)

        class Client:
            def get(self, path, params=None):
                if path.endswith("/milestones"):
                    return {
                        "milestones": [
                            {
                                "milestone_id": "M1",
                                "status": "running",
                                "updated_at": "2026-12-01T10:00:00",
                            }
                        ]
                    }
                if path.endswith("/events"):
                    return {"events": data["events"], "last_id": 8}
                return data["state"]

        render_factory_run(Client(), "org-a")

    app = AppTest.from_function(page, args=(payload,)).run(timeout=30)
    assert not app.exception
    assert [m.label for m in app.metric][:2] == ["Status", "Pakker flettet"]
    assert app.metric[1].value == "1/2"
    assert any("Seneste hændelse #8" in c.value for c in app.caption)


def test_the_board_is_offered_the_next_decision_and_nothing_while_waiting() -> None:
    from dashboard.factory_run_view import available_actions, command_rows, next_sprint

    # Sprint 2 awaits review: the board reviews it.
    offered = available_actions(STATE, [])
    assert offered["actions"] == [
        {"kind": "review_sprint", "sprint": 2, "label": "Gennemse sprint 2"}
    ]
    # After an approved sprint with work left: run the sprint that holds it.
    reviewed = {
        **STATE,
        "sprints": [
            *STATE["sprints"][:1],
            {**STATE["sprints"][1], "status": "corrected"},
        ],
    }
    assert next_sprint(reviewed) == 2
    assert available_actions(reviewed, [])["actions"][0]["kind"] == "run_sprint"
    # All merged and reviewed: finish; awaiting approval: approve.
    done = {
        **reviewed,
        "packages": {
            k: {**v, "status": "merged"} for k, v in STATE["packages"].items()
        },
    }
    assert available_actions(done, [])["actions"] == [
        {"kind": "finish", "label": "Afslut milestonen"}
    ]
    assert (
        available_actions({**done, "status": "awaiting_approval"}, [])["actions"][0][
            "kind"
        ]
        == "approve"
    )
    # While a command is open the board waits for the worker.
    open_command = {
        "kind": "run_sprint",
        "status": "running",
        "requested_by": "alice",
        "payload": {"sprint": 2},
    }
    waiting = available_actions(reviewed, [open_command])
    assert waiting == {"waiting": open_command, "actions": []}
    assert command_rows([open_command])[0]["kommando"] == "Kør sprint"
    # A merged milestone offers nothing.
    assert available_actions({**done, "status": "merged"}, [])["actions"] == []


def test_the_page_offers_the_sprint_review(monkeypatch) -> None:
    from streamlit.testing.v1 import AppTest

    payload = json.dumps({"state": STATE, "events": events()})

    def page(payload: str) -> None:
        import json

        from dashboard.factory_run_view import render_factory_run

        data = json.loads(payload)

        class Client:
            def get(self, path, params=None):
                if path.endswith("/milestones"):
                    return {
                        "milestones": [
                            {
                                "milestone_id": "M1",
                                "status": "running",
                                "updated_at": "2026-12-01T10:00:00",
                            }
                        ]
                    }
                if path.endswith("/events"):
                    return {"events": data["events"], "last_id": 8}
                if path.endswith("/commands"):
                    return {"commands": []}
                return data["state"]

        render_factory_run(Client(), "org-a")

    app = AppTest.from_function(page, args=(payload,)).run(timeout=30)
    assert not app.exception
    assert app.radio[0].label == "Gennemse sprint 2"
    assert any(b.label == "Registrér beslutningen" for b in app.button)


def test_a_change_pipeline_is_offered_to_its_running_milestone() -> None:
    """Decision 49: offered once, only for a running milestone on another pipeline."""
    from types import SimpleNamespace

    from dashboard.factory_run_view import change_offers

    def pipe(wf):
        return SimpleNamespace(workflow_id=wf, state="contracts_approved", project_name="Husregel")

    statuses = {
        "wf-1": {"context": {"work_plan": {"milestone_id": "h-M1", "fingerprint": "a"}}},
        "wf-2": {"context": {"work_plan": {"milestone_id": "h-M1", "fingerprint": "b", "packages": [{}, {}, {}]}}},
    }
    running = {"h-M1": {"status": "running", "workflow_id": "wf-1", "work_plan_fingerprint": "a"}}
    offers = change_offers([pipe("wf-1"), pipe("wf-2")], statuses, running)
    assert offers == [{"workflow_id": "wf-2", "project": "Husregel", "milestone_id": "h-M1", "packages": 3}]
    assert change_offers([pipe("wf-2")], statuses, {"h-M1": {**running["h-M1"], "pending_input": {"x": 1}}}) == []
    assert change_offers([pipe("wf-2")], statuses, {"h-M1": {**running["h-M1"], "status": "awaiting_approval"}}) == []
