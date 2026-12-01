"""The factory worker in the DOR stack: proves its sandbox, reports, carries out."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from api.dependencies import get_dor
from domain.actor import Actor, ActorType
from domain.organization import Organization
from execution.factory_events import BoundSink, NullSink
from execution.factory_follow import FollowError
from execution.factory_setup import SETTING_KEY
from execution.factory_worker import (
    WORKER_SETTING,
    project_repository,
    sandbox_selftest,
    serve,
)
from infrastructure.persistence.factory_run_store import FactoryRunStore
from infrastructure.runtime.db import build_session_factory
from runtime.core import DORRuntime
from services.runtime_settings import RuntimeSettingsStore


class Recorder(NullSink):
    def __init__(self):
        self.events = []

    def write(self, event):
        self.events.append(event)

    def bind(self, **context):
        return BoundSink(self, context)


@pytest.fixture
def stack(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'dor.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("DOR_RUNTIME_ROLE", "worker")
    runtime = DORRuntime(url)
    runtime.boot()
    for org in ("org-a", "org-b"):
        runtime.create_organization(Organization(id=org, name=org))
        runtime.register_actor(
            Actor(id="alice", type=ActorType.HUMAN, identity="alice"),
            organization_id=org,
        )
    # Only org-a has set up its factory.
    RuntimeSettingsStore(runtime.database).put(
        "org-a",
        SETTING_KEY,
        {"version": 1, "project": "husregel-register", "roles": {}, "agents": {}},
        updated_by="alice",
    )
    store = FactoryRunStore(build_session_factory(url))
    store.create_milestone("org-a", {"milestone_id": "M1", "status": "running"})
    # get_dor() is cached per process; this test's database is its own.
    get_dor.cache_clear()
    yield runtime, store
    get_dor.cache_clear()


class FakeOrg:
    def __init__(self, dor, store, organization_id, worker, fail=False):
        from execution.factory_worker import DbQueue

        self.queue = DbQueue(store, organization_id, worker)
        self.events = Recorder()
        self.ran = []
        self.fail = fail

    def run(self, command):
        if self.fail:
            raise FollowError("the contracts gate is not resolved")
        self.ran.append((command["kind"], command["requested_by"]))
        return "sprint 1: awaiting_review"


def worker_status(runtime, organization_id):
    row = RuntimeSettingsStore(runtime.database).get(organization_id, WORKER_SETTING)
    return (row or {}).get("value")


def test_the_worker_serves_set_up_organizations_and_reports(stack) -> None:
    runtime, store = stack
    store.request_command("org-a", "M1", "run_sprint", {"sprint": 1}, "alice")
    built = {}

    def build(dor, store_, organization_id, worker):
        built[organization_id] = FakeOrg(dor, store_, organization_id, worker)
        return built[organization_id]

    handled = serve(
        dor=runtime,
        store=store,
        once=True,
        selftest=lambda: {"ok": True, "detail": "ok"},
        sleep=lambda s: None,
        build=build,
    )
    assert handled == 1 and list(built) == ["org-a"]  # org-b is not set up
    assert built["org-a"].ran == [("run_sprint", "alice")]
    command = store.list_commands("org-a", "M1")[0]
    assert (command["status"], command["outcome"]) == (
        "done",
        "sprint 1: awaiting_review",
    )
    status = worker_status(runtime, "org-a")
    assert status["status"] == "ready" and status["sandbox"]["ok"] is True
    assert datetime.fromisoformat(status["heartbeat_at"]) <= datetime.now(timezone.utc)
    assert worker_status(runtime, "org-b") is None
    kinds = [e["kind"] for e in built["org-a"].events.events]
    assert kinds == ["command_started", "command_finished"]


def test_without_a_working_sandbox_the_worker_takes_no_work(stack) -> None:
    runtime, store = stack
    store.request_command("org-a", "M1", "run_sprint", {"sprint": 1}, "alice")
    handled = serve(
        dor=runtime,
        store=store,
        once=True,
        selftest=lambda: {"ok": False, "detail": "bwrap: No permissions"},
        sleep=lambda s: None,
        build=lambda *a: pytest.fail("nothing is built without a sandbox"),
    )
    assert handled == 0
    assert store.list_commands("org-a", "M1")[0]["status"] == "pending"
    status = worker_status(runtime, "org-a")
    assert status["status"] == "sandbox_failed"
    assert "No permissions" in status["sandbox"]["detail"]


def test_a_failing_command_is_reported_and_the_worker_goes_on(stack) -> None:
    runtime, store = stack
    store.request_command("org-a", "M1", "finish", {}, "alice")
    serve(
        dor=runtime,
        store=store,
        once=True,
        selftest=lambda: {"ok": True, "detail": "ok"},
        sleep=lambda s: None,
        build=lambda dor, s, org, worker: FakeOrg(dor, s, org, worker, fail=True),
    )
    command = store.list_commands("org-a", "M1")[0]
    assert command["status"] == "failed" and "contracts gate" in command["outcome"]
    assert worker_status(runtime, "org-a")["status"] == "ready"


def test_a_build_problem_is_shown_to_the_admin(stack) -> None:
    runtime, store = stack

    def broken(*args):
        raise RuntimeError("no profile holds code_auditor")

    serve(
        dor=runtime,
        store=store,
        once=True,
        selftest=lambda: {"ok": True, "detail": "ok"},
        sleep=lambda s: None,
        build=broken,
    )
    status = worker_status(runtime, "org-a")
    assert status["status"] == "not_ready" and "code_auditor" in status["detail"]


def test_the_factory_keeps_one_repository_per_organization_and_project(
    tmp_path, monkeypatch
) -> None:
    import execution.factory_worker as worker

    monkeypatch.setattr(worker, "PROJECTS_ROOT", tmp_path)
    repo = project_repository("org-a", "husregel register")
    assert repo == tmp_path / "org-a" / "husregel-register"
    head = subprocess.run(
        ["git", "rev-parse", "main"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert project_repository("org-a", "husregel register") == repo  # not recreated
    again = subprocess.run(
        ["git", "rev-parse", "main"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert again == head
    with pytest.raises(ValueError):
        project_repository("../org-b", "x")


@pytest.mark.check_sandbox
@pytest.mark.skipif(
    shutil.which("bwrap") is None, reason="platform-skip env-01: bubblewrap"
)
def test_the_real_sandbox_passes_the_self_test(monkeypatch) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    result = sandbox_selftest()
    assert result["ok"], result["detail"]


class MirroringOrg(FakeOrg):
    """An organization whose code goes to Forgejo; the first push fails."""

    def __init__(self, *args, results, **kwargs):
        super().__init__(*args, **kwargs)
        self.results = list(results)
        self.forgejo = None
        self.pushes = 0

    def mirror(self):
        self.pushes += 1
        self.forgejo = self.results.pop(0)
        return self.forgejo


def test_the_code_is_pushed_to_forgejo_after_every_command(stack) -> None:
    runtime, store = stack
    store.request_command("org-a", "M1", "run_sprint", {"sprint": 1}, "alice")
    built = {}
    failed = {"ok": False, "repository": "fabrik/p", "rejected": [], "detail": "connection refused"}
    pushed = {"ok": True, "repository": "fabrik/p", "rejected": [], "detail": ""}

    def build(dor, store_, organization_id, worker):
        built[organization_id] = MirroringOrg(
            dor, store_, organization_id, worker, results=[failed, pushed]
        )
        return built[organization_id]

    serve(
        dor=runtime,
        store=store,
        once=True,
        selftest=lambda: {"ok": True, "detail": "ok"},
        sleep=lambda s: None,
        build=build,
    )
    org = built["org-a"]
    assert org.pushes == 2  # once when built, once after the command
    assert worker_status(runtime, "org-a")["forgejo"]["ok"] is True


def test_a_failed_push_is_retried_but_not_on_every_loop(stack, monkeypatch) -> None:
    from execution import factory_worker

    org = MirroringOrg(*stack, "org-a", "w", results=[{"ok": False}, {"ok": True}])
    factory_worker._mirror(org)
    assert not factory_worker._mirror_due(org, sleep_interval=10)
    monkeypatch.setattr(factory_worker, "RETRY_MIRROR_SECONDS", 0.0)
    org._mirrored_at -= 11
    assert factory_worker._mirror_due(org, sleep_interval=10)
    factory_worker._mirror(org)
    assert not factory_worker._mirror_due(org, sleep_interval=10)  # it succeeded


def test_a_push_that_raises_does_not_stop_the_worker(stack) -> None:
    from execution import factory_worker

    org = FakeOrg(*stack, "org-a", "w")

    def boom():
        raise OSError("git is missing")

    org.mirror = boom
    factory_worker._mirror(org)
    assert org.forgejo["ok"] is False and "git is missing" in org.forgejo["detail"]


def test_each_project_gets_its_own_runner_and_repository(stack, tmp_path, monkeypatch) -> None:
    """Decision 48: a pipeline on a DOR project runs in that project's repository."""
    from types import SimpleNamespace

    from execution import factory_backend, factory_worker, first_run

    runtime, store = stack
    monkeypatch.setattr(factory_worker, "PROJECTS_ROOT", tmp_path / "projects")
    monkeypatch.setattr(factory_worker, "check_ready", lambda *a: None)
    states = {
        "husregel-M1": {"milestone_id": "husregel-M1", "workflow_id": "wf-h"},
        "M1": {"milestone_id": "M1", "workflow_id": "wf-old"},
    }
    monkeypatch.setattr(
        factory_backend,
        "factory_backend",
        lambda org: SimpleNamespace(events=Recorder(), milestones=SimpleNamespace(get=states.get)),
    )
    built = []
    monkeypatch.setattr(
        first_run,
        "build_runner",
        lambda repo, org, config: built.append(repo) or (f"runner:{repo}", "coder"),
    )
    contexts = {"wf-h": {"project_id": "uuid-1", "project_key": "husregel"}, "wf-old": {}}
    monkeypatch.setattr(
        factory_worker,
        "pipeline_snapshot",
        lambda dor, org, wf: {"pipeline": {"context": contexts[wf]}, "gates": []},
    )
    monkeypatch.setattr(first_run, "verified_pipeline", lambda reader, wf: {"wf": wf})
    ran = []
    monkeypatch.setattr(
        factory_worker,
        "execute",
        lambda command, **kw: ran.append((kw["runner"], kw["workflow_id"])) or "ok",
    )
    org = factory_worker.OrganizationWorker(runtime, store, "org-a", "w")
    assert built == []  # nothing is built before a command needs it
    org.run({"kind": "run_sprint", "milestone_id": "husregel-M1", "payload": {}})
    org.run({"kind": "run_sprint", "milestone_id": "husregel-M1", "payload": {}})
    org.run({"kind": "run_sprint", "milestone_id": "M1", "payload": {}})
    root = tmp_path / "projects" / "org-a"
    assert [Path(r).name for r in built] == ["husregel", org.default_project]
    assert ran[0] == (f"runner:{root / 'husregel'}", "wf-h") and ran[0] == ran[1]
    assert ran[2][1] == "wf-old"
    assert set(org.repositories()) == {"husregel", org.default_project}


def test_redmine_is_refreshed_after_commands_and_every_few_minutes(stack, monkeypatch) -> None:
    from execution import factory_worker

    org = FakeOrg(*stack, "org-a", "w")
    calls = []

    def show():
        calls.append(1)
        org.redmine = {"ok": True, "projects": {"husregel": {}}, "at": "now", "detail": ""}
        return org.redmine

    org.show_in_redmine = show
    factory_worker._redmine(org)
    assert calls == [1] and not factory_worker._redmine_due(org)
    org._redmine_at -= factory_worker.REDMINE_SECONDS + 1
    assert factory_worker._redmine_due(org)
    assert factory_worker._redmine_status(org)["projects"] == ["husregel"]

    def boom():
        raise OSError("redmine is down")

    org.show_in_redmine = boom
    factory_worker._redmine(org)
    assert org.redmine["ok"] is False and "redmine is down" in org.redmine["detail"]
    assert not factory_worker._redmine_due(FakeOrg(*stack, "org-a", "w"))  # no Redmine view at all
