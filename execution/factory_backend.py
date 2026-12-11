"""Where a factory worker keeps its run: in DOR when registered, else in files.

A registered worker (``DOR_API_URL``, ``DOR_FACTORY_WORKER_ID``,
``DOR_FACTORY_WORKER_CREDENTIAL``) keeps milestone state and agent logs in
DOR and sends its events there, so the GUI shows the run. Without
registration everything stays in files on the worker, as for development.
The run log is always also written locally (``DOR_RUN_LOG_DIR``), so a
broken connection to DOR never leaves the run without a log.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from execution.factory_events import ApiSink, FanoutSink, FileSink, NullSink
from execution.milestone import FileMilestoneStore
from services.agent_log_store import FileAgentLogStore
from services.factory_api_client import ApiAgentLogStore, ApiMilestoneStore, FactoryApi


@dataclass
class FactoryBackend:
    milestones: Any
    agent_logs: Any
    events: Any
    #: "dor" when the run is kept in DOR, "files" when only on this worker.
    kind: str
    api: FactoryApi | None = None
    receipt_recorder: Any = None

    def describe(self) -> str:
        if self.kind == "dor":
            via = self.api.source if self.api else "databasen"
            return f"DOR ({via}); lokal log i {run_log_dir()}"
        return f"kun filer på arbejderen; lokal log i {run_log_dir()}"


def run_log_dir() -> str:
    return os.getenv("DOR_RUN_LOG_DIR", "./var/run-logs")


class DbMilestoneStore:
    """``FileMilestoneStore``'s interface over DOR's database (inside the stack)."""

    def __init__(self, store: Any, organization_id: str) -> None:
        self._store = store
        self.organization_id = organization_id

    def get(self, milestone_id: str) -> dict[str, Any]:
        from execution.milestone import MilestoneError
        from infrastructure.persistence.factory_run_store import FactoryRunNotFound

        try:
            return self._store.get_milestone(self.organization_id, milestone_id)
        except FactoryRunNotFound as exc:
            raise MilestoneError(f"no milestone {milestone_id}") from exc

    def create(self, state: Any) -> dict[str, Any]:
        from execution.milestone import MilestoneError
        from infrastructure.persistence.factory_run_store import FactoryRunConflict

        try:
            return self._store.create_milestone(self.organization_id, state)
        except FactoryRunConflict as exc:
            raise MilestoneError(str(exc)) from exc

    def put(self, state: Any) -> dict[str, Any]:
        from execution.milestone import MilestoneError
        from infrastructure.persistence.factory_run_store import FactoryRunConflict

        try:
            return self._store.put_milestone(self.organization_id, state)
        except FactoryRunConflict as exc:
            raise MilestoneError("milestone state changed concurrently") from exc

    def write_copy(self, milestone_id: str, target: Any) -> None:
        import json

        target.write_text(
            json.dumps(self.get(milestone_id), indent=2, sort_keys=True),
            encoding="utf-8",
        )


class DbAgentLogStore:
    def __init__(self, store: Any, organization_id: str) -> None:
        self._store = store
        self.organization_id = organization_id

    def put(self, entry: Any, workflow_id: str | None = None) -> str:
        import hashlib

        from services.agent_log_store import _encode

        data = _encode(entry)
        return self._store.put_agent_log(
            self.organization_id,
            hashlib.sha256(data).hexdigest(),
            data.decode("utf-8"),
            workflow_id=workflow_id,
        )

    def get(self, reference: str) -> dict[str, Any]:
        import json

        from infrastructure.persistence.factory_run_store import FactoryRunError
        from services.agent_log_store import AgentLogError

        if not str(reference).startswith("sha256:"):
            raise AgentLogError(f"invalid agent log reference {reference!r}")
        try:
            return json.loads(
                self._store.get_agent_log(
                    self.organization_id, reference.split(":", 1)[1]
                )
            )
        except FactoryRunError as exc:
            raise AgentLogError(str(exc)) from exc


def database_store():
    """DOR's factory-run store when this process runs inside the DOR stack."""
    from execution.factory_setup import in_dor_stack

    if not in_dor_stack():
        return None
    from api.dependencies import get_factory_run_store

    return get_factory_run_store()


def factory_backend(
    organization_id: str,
    *,
    echo: bool = True,
    require_dor: bool = False,
    source: str = "factory-worker",
) -> FactoryBackend:
    store = database_store()
    if store is not None:
        # Inside the DOR stack: the database directly, as the API does.
        local = FileSink(run_log_dir(), organization_id, echo=echo)
        return FactoryBackend(
            milestones=DbMilestoneStore(store, organization_id),
            agent_logs=DbAgentLogStore(store, organization_id),
            events=FanoutSink(
                local,
                ApiSink(
                    lambda batch: store.append_events(organization_id, source, batch)
                ),
            ),
            kind="dor",
            receipt_recorder=lambda manifest: store.append_execution_receipt(
                organization_id, source, manifest
            ),
        )
    api = FactoryApi.from_environment(organization_id)
    local = FileSink(run_log_dir(), organization_id, echo=echo)
    if api is None:
        if require_dor:
            raise RuntimeError(
                "this worker is not registered with DOR: set DOR_API_URL, "
                "DOR_FACTORY_WORKER_ID and DOR_FACTORY_WORKER_CREDENTIAL "
                "(python -m execution.first_run register-worker)"
            )
        return FactoryBackend(
            milestones=FileMilestoneStore.from_environment(organization_id),
            agent_logs=FileAgentLogStore.from_environment(organization_id),
            events=FanoutSink(local),
            kind="files",
        )
    return FactoryBackend(
        milestones=ApiMilestoneStore(api),
        agent_logs=ApiAgentLogStore(api),
        events=FanoutSink(local, ApiSink(api.send_events)),
        kind="dor",
        api=api,
        receipt_recorder=api.record_execution_receipt,
    )


def null_events() -> NullSink:
    return NullSink()
