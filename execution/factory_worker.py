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
    """The runner, coder and command queue of one organization, built once."""

    def __init__(self, dor: Any, store: Any, organization_id: str, worker: str) -> None:
        from execution.factory_setup import load_config, stored_setup
        from execution.first_run import build_runner

        setup = stored_setup(organization_id) or {}
        self.organization_id = organization_id
        self.queue = DbQueue(store, organization_id, worker)
        self.project = str(setup.get("project") or "project")
        self.repository = project_repository(organization_id, self.project)
        self.runner, self.coder = build_runner(
            str(self.repository), organization_id, load_config()
        )
        self.events = self.runner._events
        self._dor = dor
        self.forgejo: dict[str, Any] | None = None

    def mirror(self) -> dict[str, Any] | None:
        """Push the project's code to Forgejo, if set up; the result is logged."""
        from services.forgejo import mirror

        result = mirror(
            self._dor.database, self.organization_id, self.repository, self.project
        )
        if result is None:
            self.forgejo = None
            return None
        self.forgejo = result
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
        else:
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
        return result

    def run(self, command: Mapping[str, Any]) -> str:
        from execution.first_run import verified_pipeline

        workflow = _workflow_of(command, self.runner, None)
        reader = SnapshotPipelineApi(
            lambda wf: pipeline_snapshot(self._dor, self.organization_id, wf)
        )
        return execute(
            command,
            runner=self.runner,
            coder=self.coder,
            source=verified_pipeline(reader, workflow),
            workflow_id=workflow,
            organization_id=self.organization_id,
        )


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
            if org is not None:
                status["forgejo"] = _forgejo_status(org)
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
                status["forgejo"] = _forgejo_status(org)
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
