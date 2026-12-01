"""The factory worker inside the DOR stack (compose service ``factory-worker``).

It serves every organization whose factory is set up in the web app. On start
it proves that its check sandbox works (Bubblewrap: no network, nothing
written outside the work tree); without that it takes no work, and says so.
Every loop it reports its status to each organization (shown under
Fabrik → Opsætning) and carries out the board's commands from the GUI, one
at a time, with the deciding member as actor. The project's repository is
kept by the factory itself, one per organization and project.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from execution.factory_events import tail
from execution.factory_follow import (
    SnapshotPipelineApi,
    _workflow_of,
    execute,
    handle,
    pipeline_snapshot,
    report_abandoned,
)

WORKER_SETTING = "factory.worker"
ACTOR_ID = "factory-worker"
PROJECTS_ROOT = Path(os.getenv("DOR_FACTORY_PROJECTS", "/srv/dor/projects"))

#: Run inside the sandbox: no network, the host's files invisible, the work
#: tree writable (the same properties the real-sandbox tests prove).
PROBE = """
import pathlib, socket, sys
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
    sys.exit("network reachable")
except OSError:
    pass
if pathlib.Path("/etc/passwd").exists():
    sys.exit("the host's files are visible")
pathlib.Path("written-in-sandbox").write_text("1")
print("sandbox ok")
"""


def sandbox_selftest() -> dict[str, Any]:
    from execution.check_sandbox import run_isolated

    previous = os.environ.get("DOR_CHECK_SANDBOX")
    os.environ["DOR_CHECK_SANDBOX"] = "required"  # the test is only meaningful required
    try:
        return _selftest(run_isolated)
    finally:
        if previous is None:
            os.environ.pop("DOR_CHECK_SANDBOX", None)
        else:
            os.environ["DOR_CHECK_SANDBOX"] = previous


def _selftest(run_isolated: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        # The probe runs as a file in the work tree, as every check does.
        (Path(tmp) / "sandbox_probe.py").write_text(PROBE, encoding="utf-8")
        try:
            result = run_isolated(
                "sandbox-selftest", [sys.executable, "sandbox_probe.py"], Path(tmp), 30
            )
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        output = str(result.get("output") or "")
        ok = (
            result.get("exit_code") == 0
            and "sandbox ok" in output
            and (Path(tmp) / "written-in-sandbox").exists()
        )
    return {
        "ok": ok,
        "sandbox": result.get("sandbox"),
        "detail": "Bubblewrap: intet netværk, værtens filer usynlige, kun arbejdsmappen skrivbar"
        if ok
        else tail(output, 600) or str(result.get("status")),
    }


class DbQueue:
    """The command queue straight from DOR's database."""

    def __init__(self, store: Any, organization_id: str, worker: str) -> None:
        self._store, self._org, self._worker = store, organization_id, worker

    def abandon(self) -> list[str]:
        return self._store.abandon_commands(self._org, self._worker)

    def claim(self) -> Mapping[str, Any] | None:
        return self._store.claim_command(self._org, self._worker)

    def finish(self, command_id: str, status: str, outcome: str) -> None:
        self._store.finish_command(
            self._org, command_id, self._worker, status=status, outcome=outcome[:4000]
        )


def organizations(dor: Any) -> list[str]:
    from sqlalchemy import select

    from infrastructure.persistence.models import OrganizationModel

    with dor.database.session() as session:
        return list(session.scalars(select(OrganizationModel.id)).all())


def ensure_actor(dor: Any, organization_id: str) -> None:
    from domain.actor import Actor, ActorType
    from infrastructure.persistence.repositories import RepositoryError

    try:
        dor.register_actor(
            Actor(id=ACTOR_ID, type=ActorType.SERVICE, identity=ACTOR_ID),
            organization_id=organization_id,
        )
    except RepositoryError:
        pass  # already there


def report_status(dor: Any, organization_id: str, status: Mapping[str, Any]) -> None:
    from services.runtime_settings import RuntimeSettingsStore

    ensure_actor(dor, organization_id)
    RuntimeSettingsStore(dor.database).put(
        organization_id,
        WORKER_SETTING,
        {**status, "heartbeat_at": datetime.now(timezone.utc).isoformat()},
        updated_by=ACTOR_ID,
    )


def project_repository(organization_id: str, project: str) -> Path:
    """The factory's own repository for a project; created with an empty main."""
    from services.tenant_paths import tenant_directory

    name = "".join(c if c.isalnum() or c in "-_" else "-" for c in project) or "project"
    repo = tenant_directory(PROJECTS_ROOT, organization_id) / name
    if not (repo / ".git").is_dir():
        repo.mkdir(parents=True, exist_ok=True)

        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

        git("init", "-q", "-b", "main")
        git("config", "user.name", "DOR factory")
        git("config", "user.email", "factory@dor.invalid")
        git("commit", "-q", "--allow-empty", "-m", f"{project}: start")
    return repo


class OrganizationWorker:
    """The command queue of one organization and a runner per DOR project.

    A pipeline started on a DOR project carries the project's id; its
    milestones, its repository in the factory and in Forgejo are the
    project's own (decision 48). A pipeline without a project uses the
    project name of the factory setup, as before.
    """

    def __init__(self, dor: Any, store: Any, organization_id: str, worker: str) -> None:
        from execution.factory_backend import factory_backend
        from execution.factory_setup import load_config, stored_setup

        setup = stored_setup(organization_id) or {}
        self.organization_id = organization_id
        self.queue = DbQueue(store, organization_id, worker)
        self.default_project = str(setup.get("project") or "project")
        self._config = load_config()
        self._dor = dor
        backend = factory_backend(organization_id)
        self.events = backend.events
        self._milestones = backend.milestones
        self._runs: dict[str, tuple[Any, Any, Path]] = {}
        self._run_store = store
        self.forgejo: dict[str, Any] | None = None
        self.redmine: dict[str, Any] | None = None
        check_ready(organization_id, setup)

    def _project(self, key: str | None) -> tuple[Any, Any, Path]:
        """(runner, coder, repository) for a project's key, built on first use."""
        from execution.factories import project_key
        from execution.first_run import build_runner

        name = project_key(key) if key else self.default_project
        if name not in self._runs:
            repository = project_repository(self.organization_id, name)
            runner, coder = build_runner(
                str(repository), self.organization_id, self._config
            )
            self._runs[name] = (runner, coder, repository)
        return self._runs[name]

    def repositories(self) -> dict[str, Path]:
        """Every project repository of the organization: built now or before a restart."""
        from services.tenant_paths import tenant_directory

        found = {name: repo for name, (_, _, repo) in self._runs.items()}
        root = tenant_directory(PROJECTS_ROOT, self.organization_id)
        if root.is_dir():
            for path in sorted(root.iterdir()):
                if (path / ".git").is_dir():
                    found.setdefault(path.name, path)
        return found

    def mirror(self) -> dict[str, Any] | None:
        """Push every project's code to Forgejo, if set up; each result is logged."""
        from services.forgejo import mirror

        results = []
        for name, repository in self.repositories().items():
            result = mirror(self._dor.database, self.organization_id, repository, name)
            if result is None:
                self.forgejo = None
                return None
            results.append(result)
            self._log_push(result)
        if not results:
            return self.forgejo
        failed = [r for r in results if not r["ok"]]
        self.forgejo = {
            "ok": not failed,
            "repository": ", ".join(r["repository"] for r in results),
            "url": results[0]["url"],
            "at": results[-1]["at"],
            "rejected": [ref for r in failed for ref in r["rejected"]],
            "detail": "; ".join(
                f"{r['repository']}: {r['detail'] or ', '.join(r['rejected'])}"
                for r in failed
            ),
        }
        return self.forgejo

    def show_in_redmine(self) -> dict[str, Any] | None:
        """Bring the projects' Redmine view up to date, if Redmine is set up."""
        from services.redmine_projection import project_all

        from api.dependencies import get_change_request_store

        result = project_all(
            self._dor,
            self._run_store,
            self.organization_id,
            change_requests=get_change_request_store(),
        )
        self.redmine = result
        if result is None:
            return None
        changed = {
            key: counts
            for key, counts in result["projects"].items()
            if counts["created"] or counts["updated"] or counts.get("received")
        }
        if changed:
            self.events.emit(
                "redmine_synced",
                "Redmine opdateret: "
                + "; ".join(
                    f"{key} ({c['created']} oprettet, {c['updated']} ændret"
                    + (f", {c['received']} kravændring(er) modtaget" if c.get("received") else "")
                    + ")"
                    for key, c in changed.items()
                ),
                milestone_id="factory",
                projects=changed,
            )
        if not result["ok"]:
            self.events.emit(
                "redmine_sync_failed",
                f"Redmine kunne ikke opdateres: {result['detail']}",
                level="error",
                milestone_id="factory",
                detail=result["detail"],
            )
        return result

    def _log_push(self, result: Mapping[str, Any]) -> None:
        if result["ok"]:
            if result["refs"]:
                self.events.emit(
                    "forgejo_pushed",
                    f"Koden er skubbet til Forgejo {result['repository']}: "
                    + ", ".join(result["refs"]),
                    milestone_id="factory",
                    repository=result["repository"],
                    refs=result["refs"],
                )
            return
        self.events.emit(
            "forgejo_push_failed",
            f"Koden kunne ikke skubbes til Forgejo {result['repository']}: "
            f"{result['detail'] or ', '.join(result['rejected'])}",
            level="error",
            milestone_id="factory",
            repository=result["repository"],
            rejected=result["rejected"],
            detail=result["detail"],
        )

    def run(self, command: Mapping[str, Any]) -> str:
        from types import SimpleNamespace

        from execution.first_run import verified_pipeline

        workflow = _workflow_of(command, SimpleNamespace(_store=self._milestones), None)
        snapshot = pipeline_snapshot(self._dor, self.organization_id, workflow)
        context = snapshot["pipeline"].get("context") or {}
        runner, coder, _ = self._project(context.get("project_key"))
        reader = SnapshotPipelineApi(
            lambda wf: snapshot
            if wf == workflow
            else pipeline_snapshot(self._dor, self.organization_id, wf)
        )
        return execute(
            command,
            runner=runner,
            coder=coder,
            source=verified_pipeline(reader, workflow),
            workflow_id=workflow,
            organization_id=self.organization_id,
        )


def check_ready(organization_id: str, setup: Mapping[str, Any]) -> None:
    """Fail now, not at the first command, if a role or an agent cannot be used."""
    from api.dependencies import resolve_bot_model_for
    from execution.factory_setup import AGENT_SLOTS, agent_key

    for role, profile in sorted((setup.get("roles") or {}).items()):
        try:
            resolve_bot_model_for(organization_id, profile)
        except Exception as exc:  # noqa: BLE001 - named for the admin
            raise RuntimeError(f"rollen {role} ({profile}) kan ikke bruges: {exc}") from exc
    for slot in AGENT_SLOTS:
        agent_key(organization_id, slot)


RETRY_MIRROR_SECONDS = 300.0


def _mirror(org: Any) -> None:
    """Best effort: a failed push is logged and retried; it never stops the work."""
    push = getattr(org, "mirror", None)
    if push is None:
        return
    org._mirrored_at = time.monotonic()
    try:
        push()
    except Exception as exc:  # noqa: BLE001 - reported to the admin, retried later
        org.forgejo = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def _mirror_due(org: Any, *, sleep_interval: float) -> bool:
    """A failed push is retried every few minutes until it succeeds."""
    result = getattr(org, "forgejo", None)
    if not result or result.get("ok"):
        return False
    last = getattr(org, "_mirrored_at", 0.0)
    return time.monotonic() - last >= max(RETRY_MIRROR_SECONDS, sleep_interval)


REDMINE_SECONDS = 300.0


def _redmine(org: Any) -> None:
    """Best effort, like the push: Redmine is a view and never stops the work."""
    show = getattr(org, "show_in_redmine", None)
    if show is None:
        return
    org._redmine_at = time.monotonic()
    try:
        show()
    except Exception as exc:  # noqa: BLE001 - reported to the admin, retried later
        org.redmine = {"ok": False, "detail": f"{type(exc).__name__}: {exc}", "projects": {}}


def _redmine_due(org: Any) -> bool:
    """The pipelines move in the API too, so the view is refreshed every few minutes."""
    if getattr(org, "show_in_redmine", None) is None:
        return False
    return time.monotonic() - getattr(org, "_redmine_at", 0.0) >= REDMINE_SECONDS


def _redmine_status(org: Any) -> dict[str, Any] | None:
    result = getattr(org, "redmine", None)
    if not result:
        return None
    return {
        "ok": result.get("ok"),
        "at": result.get("at"),
        "projects": sorted((result.get("projects") or {}).keys()),
        "detail": result.get("detail"),
    }


def _forgejo_status(org: Any) -> dict[str, Any] | None:
    result = getattr(org, "forgejo", None)
    if not result:
        return None
    return {
        key: result.get(key)
        for key in ("ok", "repository", "url", "at", "rejected", "detail")
    }


def serve(
    *,
    dor: Any,
    store: Any,
    interval: float = 10.0,
    once: bool = False,
    selftest: Callable[[], Mapping[str, Any]] = sandbox_selftest,
    sleep: Callable[[float], None] = time.sleep,
    build: Callable[..., Any] = OrganizationWorker,
) -> int:
    """Serve every set-up organization until stopped; returns commands handled."""
    from execution.factory_setup import stored_setup

    worker = f"factory@{socket.gethostname()}"
    sandbox = dict(selftest())
    print(
        f"factory worker {worker}: sandbox {'ok' if sandbox['ok'] else 'FAILED'}: {sandbox['detail']}",
        flush=True,
    )
    built: dict[str, Any] = {}
    handled = 0
    while True:
        busy = False
        for organization_id in organizations(dor):
            if not stored_setup(organization_id):
                continue
            status = {
                "worker": worker,
                "status": "ready" if sandbox["ok"] else "sandbox_failed",
                "sandbox": sandbox,
            }
            try:
                if sandbox["ok"] and organization_id not in built:
                    built[organization_id] = build(dor, store, organization_id, worker)
                    report_abandoned(
                        built[organization_id].queue, built[organization_id].events
                    )
                    _mirror(built[organization_id])
            except Exception as exc:  # noqa: BLE001 - shown to the admin, retried next loop
                status.update(status="not_ready", detail=f"{type(exc).__name__}: {exc}")
            org = built.get(organization_id)
            if org is not None and _mirror_due(org, sleep_interval=interval):
                _mirror(org)
            if org is not None and _redmine_due(org):
                _redmine(org)
            if org is not None:
                status["forgejo"] = _forgejo_status(org)
                status["redmine"] = _redmine_status(org)
            report_status(dor, organization_id, status)
            if org is None:
                continue
            command = org.queue.claim()
            if command:
                busy = True
                handled += 1
                report_status(
                    dor,
                    organization_id,
                    {**status, "status": "working", "command": command["kind"]},
                )
                handle(command, org.queue, events=org.events, run=org.run)
                _mirror(org)
                _redmine(org)
                status["forgejo"] = _forgejo_status(org)
                status["redmine"] = _redmine_status(org)
                report_status(dor, organization_id, status)
        if once and not busy:
            return handled
        if not busy:
            sleep(interval)


def main() -> int:
    from api.dependencies import get_dor, get_factory_run_store

    serve(
        dor=get_dor(),
        store=get_factory_run_store(),
        interval=float(os.getenv("DOR_FACTORY_POLL_SECONDS", "10")),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
