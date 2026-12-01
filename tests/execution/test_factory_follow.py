"""The worker carries out the board's commands, as the board member who asked."""

from __future__ import annotations

import pytest

from execution.factory_events import BoundSink, NullSink
from execution.factory_follow import (
    FollowError,
    WorkerPipelineApi,
    _workflow_of,
    execute,
    follow,
)
from services.factory_api_client import FactoryApiError

SOURCE = {
    "work_plan": {"milestone_id": "M1"},
    "binding": {"kravspec fingerprint (plan)": "f" * 64},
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


class FakeStore:
    def __init__(self):
        self.states = {"M1": {"milestone_id": "M1", "workflow_id": "wf-1"}}
        self.puts = []

    def get(self, milestone_id):
        return dict(self.states[milestone_id])

    def put(self, state):
        self.puts.append(state)
        self.states[state["milestone_id"]] = state
        return state


class FakeWorkspaces:
    def __init__(self, main="a" * 40):
        self.refs = {"refs/heads/main": main}

    def resolve(self, ref):
        return self.refs[ref]

    def is_ancestor(self, older, newer):
        return True

    def update_ref(self, ref, new, old):
        assert self.refs[ref] == old
        self.refs[ref] = new


class FakeRunner:
    def __init__(self, fail: str | None = None):
        self.calls = []
        self.fail = fail
        self._store = FakeStore()
        self._workspaces = FakeWorkspaces()

    def start(self, plan, *, requirements_fingerprint, actor, review_mode):
        self.calls.append(("start", plan["milestone_id"], actor, review_mode))
        self._store.states["M1"] = {
            "milestone_id": "M1",
            "sprint_plan": [{"sprint": 1}, {"sprint": 2}],
        }
        return self._store.states["M1"]

    def mark_merged(self, milestone, *, main_sha, actor, backup_dir):
        self.calls.append(("mark_merged", milestone, main_sha, actor))
        return {"status": "merged"}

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


def test_the_board_starts_and_merges_the_milestone_from_the_gui() -> None:
    api = FakeApi(
        [
            command("c1", "start", workflow_id="wf-1", review_mode="daily"),
            command("c2", "merge", by="soren"),
        ]
    )
    runner = FakeRunner()
    head = "b" * 40
    verified = []

    def verify(reader, workflow_id):
        verified.append(workflow_id)
        return SOURCE

    handled, _ = run(api, runner, verify=verify)
    assert handled == 2 and verified == ["wf-1", "wf-1"]
    assert runner.calls[0] == ("start", "M1", "alice", "daily")
    # The pipeline is remembered with the milestone, for every later command.
    assert runner._store.puts[0]["workflow_id"] == "wf-1"
    assert "2 sprints planlagt" in api.finished["c1"]["outcome"]
    # Merge needs an approved milestone: refused before anything moves.
    assert api.finished["c2"]["status"] == "failed"
    assert "only an approved milestone" in api.finished["c2"]["outcome"]

    runner._store.states["M1"].update(status="approved", approved_head_sha=head)
    api = FakeApi([command("c3", "merge", by="soren")])
    run(api, runner)
    assert runner._workspaces.refs["refs/heads/main"] == head  # fast-forward
    assert runner.calls[-1] == ("mark_merged", "M1", head, "soren")
    assert api.finished["c3"]["status"] == "done"


def test_only_the_worker_rereads_the_pipelines(monkeypatch) -> None:
    """The API persists its own changes; the worker must read them again."""
    from execution.factory_follow import refresh

    class Orchestrator:
        _state_store = object()
        restored = 0

        def _restore(self):
            self.restored += 1

    orchestrator = Orchestrator()
    monkeypatch.setenv("DOR_RUNTIME_ROLE", "api")
    refresh(orchestrator)
    assert orchestrator.restored == 0
    monkeypatch.setenv("DOR_RUNTIME_ROLE", "factory-worker")
    refresh(orchestrator)
    assert orchestrator.restored == 1
    orchestrator._state_store = None
    refresh(orchestrator)
    assert orchestrator.restored == 1


def test_the_board_takes_an_approved_change_into_the_milestone() -> None:
    """Decision 49: the change pipeline's verified plan goes to take_plan."""
    taken = {}

    class Runner(FakeRunner):
        def take_plan(self, milestone, plan, *, workflow_id, requirements_fingerprint, actor):
            taken.update(milestone=milestone, workflow=workflow_id, fp=requirements_fingerprint, actor=actor)
            return {}

    outcome = execute(
        {**command("c1", "take_change", workflow_id="wf-2", by="soren")},
        runner=Runner(),
        coder=None,
        source={**SOURCE, "work_plan": {"milestone_id": "M1", "packages": [{}, {}]}},
        workflow_id="wf-2",
        organization_id="org-a",
    )
    assert taken == {"milestone": "M1", "workflow": "wf-2", "fp": "f" * 64, "actor": "soren"}
    assert "2 pakker gælder fra næste sprintstart" in outcome
    assert _workflow_of(command("c1", "take_change", workflow_id="wf-2"), Runner(), None) == "wf-2"
