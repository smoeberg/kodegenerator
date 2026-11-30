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

    def describe(self) -> str:
        if self.kind == "dor":
            return f"DOR ({self.api.source if self.api else ''}); lokal log i {run_log_dir()}"
        return f"kun filer på arbejderen; lokal log i {run_log_dir()}"


def run_log_dir() -> str:
    return os.getenv("DOR_RUN_LOG_DIR", "./var/run-logs")


def factory_backend(
    organization_id: str, *, echo: bool = True, require_dor: bool = False
) -> FactoryBackend:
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
    )


def null_events() -> NullSink:
    return NullSink()
