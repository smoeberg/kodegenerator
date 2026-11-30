"""The worker carries out the board's commands, as the board member who asked."""

from __future__ import annotations

import pytest

from execution.factory_events import BoundSink, NullSink
from execution.factory_follow import FollowError, WorkerPipelineApi, execute, follow
from services.factory_api_client import FactoryApiError

SOURCE = {
    "work_plan": {"milestone_id": "M1"},
    "contracts": {"modules": []},
    "requirements": {"requirements": []},
    "architecture": {"style": "modular"},
}


class Recorder(NullSink):
    def __init__(self):
        self.events = []

    def write(self, event):
        self.events.append(event)

    def bind(self, **context):
        return BoundSink(self, context)


class FakeRunner:
    def __init__(self, fail: str | None = None):
        self.calls = []
        self.fail = fail

    def _maybe_fail(self, name):
        if self.fail == name:
            raise RuntimeError(f"{name} broke")

    def start_sprint(self, milestone, number, *, actor):
        self.calls.append(("start_sprint", milestone, number, actor))
        return {"sprints": [{"sprint": number, "status": "started"}]}

    def run_sprint(self, milestone, number, plan, contracts, kravspec, **kw):
        self._maybe_fail("run_sprint")
        self.calls.append(("run_sprint", milestone, number, kw["actor_id"]))
        return {
            "sprints": [
                {
                    "sprint": number,
                    "status": "awaiting_review",
                    "exceptions": ["module-a"],
                }
            ]
        }

    def review_sprint(self, milestone, number, decision, *, reviewer, note):
        self.calls.append(
            ("review_sprint", milestone, number, decision, reviewer, note)
        )
        return {"sprints": [{"sprint": number, "status": decision}]}

    def finish(self, milestone, contracts, kravspec, **kw):
        self.calls.append(("finish", milestone, kw["actor_id"]))
        return {"status": "awaiting_approval", "milestone_review": {"status": "passed"}}

    def approve(self, milestone, *, approver):
        self.calls.append(("approve", milestone, approver))
        return {"status": "approved"}


class FakeApi:
    def __init__(self, commands, abandoned=()):
        self.queue = list(commands)
        self.finished = {}
        self.abandoned = list(abandoned)

    def call(self, method, path, *, json_body=None, params=None):
        if path == "/commands/abandon":
            return {"abandoned": self.abandoned}
        if path == "/commands/claim":
            return {"command": self.queue.pop(0) if self.queue else None}
        if path.endswith("/finish"):
            self.finished[path.split("/")[2]] = json_body
            return {}
        if path.startswith("/pipelines/"):
            if path.endswith("missing"):
                raise FactoryApiError("not found", 404)
            return {
                "pipeline": {"current_state": "contracts_approved"},
                "gates": [{"id": "g"}],
            }
        raise AssertionError(path)


def command(command_id, kind, by="alice", **payload):
    return {
        "command_id": command_id,
        "milestone_id": "M1",
        "kind": kind,
        "payload": payload,
        "requested_by": by,
    }


def run(api, runner, verify=lambda reader, wf: SOURCE):
    events = Recorder()
    handled = follow(
        api,
        organization_id="org-a",
        workflow_id="wf-1",
        build=lambda: (runner, "coder", events),
        verify=verify,
        once=True,
    )
    return handled, events.events


def test_the_board_s_commands_run_in_order_as_the_member_who_asked() -> None:
    api = FakeApi(
        [
            command("c1", "run_sprint", sprint=1),
            command(
                "c2",
                "review_sprint",
                by="soren",
                sprint=1,
                decision="corrected",
                note="ok",
            ),
            command("c3", "finish"),
            command("c4", "approve", by="soren"),
        ]
    )
    runner = FakeRunner()
    handled, events = run(api, runner)
    assert handled == 4
    assert runner.calls == [
        ("start_sprint", "M1", 1, "alice"),
        ("run_sprint", "M1", 1, "alice"),
        ("review_sprint", "M1", 1, "corrected", "soren", "ok"),
        ("finish", "M1", "alice"),
        ("approve", "M1", "soren"),
    ]
    assert api.finished["c1"] == {
        "status": "done",
        "outcome": "sprint 1: awaiting_review; undtagelser: module-a",
    }
    assert api.finished["c4"]["outcome"] == "milestone approved af soren"
    kinds = [e["kind"] for e in events]
    assert kinds.count("command_started") == 4 and kinds.count("command_finished") == 4
    assert all(e["milestone_id"] == "M1" for e in events)


def test_a_failing_command_is_reported_and_the_next_still_runs() -> None:
    api = FakeApi([command("c1", "run_sprint", sprint=2), command("c2", "approve")])
    handled, events = run(api, FakeRunner(fail="run_sprint"))
    assert handled == 2
    assert api.finished["c1"]["status"] == "failed"
    assert "run_sprint broke" in api.finished["c1"]["outcome"]
    failed = next(e for e in events if e["kind"] == "command_failed")
    assert failed["level"] == "error" and "Traceback" in failed["data"]["traceback"]
    assert api.finished["c2"]["status"] == "done"


def test_a_pipeline_that_does_not_verify_stops_the_command() -> None:
    def refuse(reader, workflow_id):
        raise RuntimeError("the contracts gate is not resolved")

    api = FakeApi([command("c1", "finish")])
    runner = FakeRunner()
    run(api, runner, verify=refuse)
    assert runner.calls == []
    assert "contracts gate" in api.finished["c1"]["outcome"]


def test_cut_off_commands_are_reported_at_start() -> None:
    _, events = run(FakeApi([], abandoned=["c9"]), FakeRunner())
    assert events[0]["kind"] == "commands_abandoned" and events[0]["level"] == "warning"


def test_a_command_for_another_milestone_is_refused() -> None:
    with pytest.raises(FollowError, match="pipeline's milestone is M1"):
        execute(
            {**command("c1", "finish"), "milestone_id": "M2"},
            runner=FakeRunner(),
            coder=None,
            source=SOURCE,
            workflow_id="wf-1",
            organization_id="org-a",
        )


def test_the_worker_reads_the_pipeline_like_first_run_does() -> None:
    reader = WorkerPipelineApi(FakeApi([]))
    assert reader.call("GET", "/pipeline/wf-1") == (
        200,
        {"current_state": "contracts_approved"},
    )
    assert reader.call("GET", "/api/v1/pipeline-gates/wf-1") == (200, [{"id": "g"}])
    assert reader.call("GET", "/pipeline/missing")[0] == 404
    with pytest.raises(FollowError):
        reader.call("POST", "/pipeline/wf-1/advance")
