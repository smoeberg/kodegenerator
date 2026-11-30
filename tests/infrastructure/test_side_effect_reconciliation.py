"""A worker that dies between the external mutation and its receipt.

The SQL store hands an expired ``in_progress`` lease to the next worker. That
worker must not mutate the target again blindly: it asks the target whether
the mutation already happened (a reconciler), records what it finds, and only
runs the operation if nothing is there. Without a reconciler it fails closed.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from execution.pipeline_executors import DeployExecutor, ReleaseExecutor
from infrastructure.persistence.models import Base
from infrastructure.persistence.side_effect_store import SQLAlchemySideEffectStore
from services.factory_workspace import FactoryWorkspaceError, FactoryWorkspaceManager
from services.side_effects import (
    SideEffectConflictError,
    SideEffectCoordinator,
    SideEffectInProgressError,
    SideEffectNeedsReconciliation,
)

KEY = {"organization_id": "org-1", "action": "release.publish"}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def pass_lease(self) -> None:
        self.now += timedelta(seconds=61)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def coordinator(tmp_path, clock) -> SideEffectCoordinator:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'side-effects.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    store = SQLAlchemySideEffectStore(sessions, lease_seconds=60, clock=clock)
    return SideEffectCoordinator(store)


def die_after_mutation(coordinator, key: str, request: dict, target: list) -> None:
    """The first worker reaches the target, then dies before the receipt."""

    class WorkerDied(BaseException):
        pass

    def operation():
        target.append("mutated")
        raise WorkerDied

    with pytest.raises(WorkerDied):
        coordinator.execute(
            **KEY, idempotency_key=key, request_data=request, operation=operation
        )


def test_a_takeover_without_a_reconciler_fails_closed(coordinator, clock) -> None:
    target: list[str] = []
    die_after_mutation(coordinator, "k1", {"v": 1}, target)
    clock.pass_lease()

    with pytest.raises(SideEffectNeedsReconciliation, match="reconcile it by hand"):
        coordinator.execute(
            **KEY,
            idempotency_key="k1",
            request_data={"v": 1},
            operation=lambda: target.append("again") or {},
        )
    assert target == ["mutated"]
    # The lease is kept: nobody else runs it before it expires again.
    with pytest.raises(SideEffectInProgressError):
        coordinator.execute(
            **KEY, idempotency_key="k1", request_data={"v": 1}, operation=dict
        )


def test_a_reconciler_that_finds_the_mutation_records_it(coordinator, clock) -> None:
    target: list[str] = []
    die_after_mutation(coordinator, "k2", {"v": 1}, target)
    clock.pass_lease()

    result, replayed = coordinator.execute(
        **KEY,
        idempotency_key="k2",
        request_data={"v": 1},
        operation=lambda: target.append("again") or {},
        reconcile=lambda: {"pr_number": 7} if target else None,
    )
    assert (result, replayed) == ({"pr_number": 7, "reconciled": True}, False)
    assert target == ["mutated"]
    again, replayed = coordinator.execute(
        **KEY, idempotency_key="k2", request_data={"v": 1}, operation=dict
    )
    assert again == result and replayed is True


def test_a_reconciler_that_finds_nothing_lets_the_operation_run(
    coordinator, clock
) -> None:
    calls: list[str] = []

    class WorkerDied(BaseException):
        pass

    def dies_before_the_target():
        raise WorkerDied

    with pytest.raises(WorkerDied):
        coordinator.execute(
            **KEY,
            idempotency_key="k3",
            request_data={"v": 1},
            operation=dies_before_the_target,
        )
    clock.pass_lease()

    result, _ = coordinator.execute(
        **KEY,
        idempotency_key="k3",
        request_data={"v": 1},
        operation=lambda: calls.append("ran") or {"ok": True},
        reconcile=lambda: None,
    )
    assert result == {"ok": True} and calls == ["ran"]


def test_an_ordinary_failure_is_retried_without_reconciliation(coordinator) -> None:
    def fails():
        raise TimeoutError

    with pytest.raises(TimeoutError):
        coordinator.execute(
            **KEY, idempotency_key="k4", request_data={"v": 1}, operation=fails
        )
    result, _ = coordinator.execute(
        **KEY,
        idempotency_key="k4",
        request_data={"v": 1},
        operation=lambda: {"ok": True},
        reconcile=lambda: pytest.fail("a recorded failure needs no reconciliation"),
    )
    assert result == {"ok": True}


def test_an_operator_resolves_a_lease_nothing_could_reconcile(
    coordinator, clock
) -> None:
    die_after_mutation(coordinator, "k5", {"v": 1}, [])
    clock.pass_lease()
    receipt = coordinator.resolve(
        **KEY, idempotency_key="k5", request_data={"v": 1}, result={"pr_number": 9}
    )
    assert receipt == {"pr_number": 9, "reconciled": True, "reconciled_by": "operator"}
    replay, replayed = coordinator.execute(
        **KEY, idempotency_key="k5", request_data={"v": 1}, operation=dict
    )
    assert replay == receipt and replayed is True

    # "It never happened" frees the key to run again.
    die_after_mutation(coordinator, "k6", {"v": 1}, [])
    clock.pass_lease()
    assert (
        coordinator.resolve(
            **KEY, idempotency_key="k6", request_data={"v": 1}, result=None
        )
        is None
    )
    result, _ = coordinator.execute(
        **KEY, idempotency_key="k6", request_data={"v": 1}, operation=lambda: {"n": 1}
    )
    assert result == {"n": 1}

    with pytest.raises(SideEffectConflictError, match="no earlier attempt"):
        coordinator.resolve(
            **KEY, idempotency_key="k7", request_data={"v": 1}, result=None
        )


# --------------------------------------------------------------------- #
# The executors' reconcilers
# --------------------------------------------------------------------- #
def release_grant() -> MagicMock:
    grant = MagicMock()
    grant.verified = True
    grant.action = "release.publish"
    grant.resource = "repository:acme/app"
    grant.parameters = (("patch_id", "patch-1.0.0"), ("base_branch", "main"))
    return grant


def release_payload() -> dict:
    return {
        "task_id": "task-release-1",
        "organization_id": "org-1",
        "owner": "acme",
        "repo": "app",
        "token": "never-persist-this",
        "version": "1.0.0",
        "patch_id": "patch-1.0.0",
        "patch_content": "diff --git a/a b/a\n",
        "authority_grant": release_grant(),
        "test_results": {"status": "passed", "failures": 0},
    }


class DyingPublisher:
    """Opens the PR, then the worker dies; ``find_pull_request`` sees it."""

    opened: ClassVar[list[tuple[str, str]]] = []
    lookups: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, **kwargs) -> None:
        pass

    def publish_patch_as_pr(self, *, pr_metadata, **kwargs):
        type(self).opened.append((pr_metadata.branch, pr_metadata.base_branch))
        raise KeyboardInterrupt  # the worker is killed after GitHub accepted it

    def find_pull_request(self, head, base):
        type(self).lookups.append((head, base))
        if (head, base) not in type(self).opened:
            return None
        return {
            "number": 42,
            "html_url": "https://github.com/acme/app/pull/42",
            "head": {"sha": "abc123"},
        }


def test_a_lost_release_receipt_is_reconciled_from_github(coordinator, clock) -> None:
    DyingPublisher.opened, DyingPublisher.lookups = [], []
    executor = ReleaseExecutor(
        publisher_factory=DyingPublisher, side_effects=coordinator
    )
    with pytest.raises(KeyboardInterrupt):
        executor.execute(release_payload())
    clock.pass_lease()

    result = executor.execute(release_payload())
    assert DyingPublisher.opened == [("release/1.0.0", "main")]
    assert DyingPublisher.lookups == [("release/1.0.0", "main")]
    release = result["release"]
    assert release["pr_number"] == 42 and release["commit_hash"] == "abc123"
    assert release["branch"] == "release/1.0.0" and result["reconciled"] is True


def deploy_grant() -> MagicMock:
    grant = MagicMock()
    grant.verified = True
    grant.action = "pipeline.deploy"
    grant.resource = "repo"
    grant.parameters = (
        ("environment", "prod"),
        ("target", "docker-compose.yml"),
        ("release", "v1"),
    )
    return grant


def deploy_payload() -> dict:
    return {
        "task_id": "task-deploy-1",
        "organization_id": "org-1",
        "repository": "repo",
        "project_name": "app",
        "environment": "prod",
        "target": "docker-compose.yml",
        "release": "v1",
        "authority_grant": deploy_grant(),
    }


class DyingDeployBackend:
    def __init__(self, can_look: bool) -> None:
        self.deploys = 0
        if can_look:
            self.find_deployment = self._find

    def deploy(self, *args, **kwargs):
        self.deploys += 1
        raise KeyboardInterrupt

    def _find(self, project_name, environment, target, release):
        assert (project_name, environment, release) == ("app", "prod", "v1")
        return {
            "image_tag": "registry/app:prod-abc",
            "url": "https://app.example",
            "deployed_at": "2026-11-30T00:00:00+00:00",
        }


def test_a_deploy_backend_that_can_look_reconciles(coordinator, clock) -> None:
    backend = DyingDeployBackend(can_look=True)
    executor = DeployExecutor(backend, side_effects=coordinator)
    with pytest.raises(KeyboardInterrupt):
        executor.execute(deploy_payload())
    clock.pass_lease()

    result = executor.execute(deploy_payload())
    assert backend.deploys == 1
    assert result["deployment"]["image_tag"] == "registry/app:prod-abc"


def test_a_deploy_backend_that_cannot_look_fails_closed(coordinator, clock) -> None:
    backend = DyingDeployBackend(can_look=False)
    executor = DeployExecutor(backend, side_effects=coordinator)
    with pytest.raises(KeyboardInterrupt):
        executor.execute(deploy_payload())
    clock.pass_lease()

    with pytest.raises(SideEffectNeedsReconciliation):
        executor.execute(deploy_payload())
    assert backend.deploys == 1


# --------------------------------------------------------------------- #
# The candidate push
# --------------------------------------------------------------------- #
def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def test_a_lost_push_receipt_is_reconciled_from_the_remote(tmp_path) -> None:
    remote = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.test")
    git(repo, "commit", "-q", "--allow-empty", "-m", "seed")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")

    factory = FactoryWorkspaceManager(repo)
    base = git(repo, "rev-parse", "HEAD").strip()
    workspace = factory.create(
        execution_id="exec-1", candidate_id="cand-1", base_sha=base
    )
    head = git(workspace.path, "rev-parse", "HEAD").strip()

    assert factory._pushed(workspace, "origin", head) is None
    git(workspace.path, "push", "-q", "origin", f"HEAD:refs/heads/{workspace.branch}")
    assert factory._pushed(workspace, "origin", head) == {
        "branch": workspace.branch,
        "head_sha": head,
    }
    with pytest.raises(FactoryWorkspaceError, match="different commit"):
        factory._pushed(workspace, "origin", "0" * 40)


def test_find_pull_request_asks_github_for_any_state(monkeypatch) -> None:
    from services.github_pr_bot import GitHubPRBot
    from services.github_pr_contracts import TokenAuthConfig

    seen: dict = {}

    class Response:
        status_code = 200
        headers: ClassVar[dict] = {"x-ratelimit-remaining": "100"}
        text = "[]"

        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    def request(method, url, **kwargs):
        seen.update(method=method, url=url, params=kwargs["params"])
        return Response(seen.get("reply", []))

    monkeypatch.setattr("services.github_pr_api.requests.request", request)
    bot = GitHubPRBot(
        owner="acme", repo="app", auth_config=TokenAuthConfig(token="t" * 40)
    )
    assert bot.find_pull_request("release/1.0.0", "main") is None
    assert seen["method"] == "GET" and seen["url"].endswith("/repos/acme/app/pulls")
    assert seen["params"] == {
        "head": "acme:release/1.0.0",
        "base": "main",
        "state": "all",
    }
    seen["reply"] = [{"number": 42}]
    assert bot.find_pull_request("release/1.0.0", "main") == {"number": 42}
