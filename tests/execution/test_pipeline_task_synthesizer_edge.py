"""The queue-driven synthesizer stamps receipts with the queue's workflow edge."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.actor import Actor, ActorType
from domain.principal import Principal
from domain.task_execution import TaskExecutionRequest, TaskExecutionStatus
from execution.pipeline_task_synthesizer import PipelineTaskSynthesizer
from services.task_execution_service import (
    DictTaskExecutorFactory,
    TaskExecutionService,
)
from services.swarm_task_queue import QueuedTask


class MemorySession:
    def commit(self) -> None:
        pass


class MemoryEvents:
    def __init__(self) -> None:
        self.items: list[Any] = []

    def append(self, event) -> None:
        self.items.append(event)


class MemoryExecutions:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], Any] = {}

    def get(self, execution_id, organization_id):
        return self.items.get((execution_id, organization_id))

    def add(self, receipt):
        self.items[(receipt.execution_id, receipt.organization_id)] = receipt

    def update(self, receipt):
        self.items[(receipt.execution_id, receipt.organization_id)] = receipt


@dataclass
class MemoryAuthority:
    capabilities: set[str]

    def get_effective_capabilities(self, actor_id, organization_id):
        return set(self.capabilities)


class MemoryActors:
    def __init__(self, actor: Actor | None, organization_id: str = "org-a") -> None:
        self.actor = actor
        self.organization_id = organization_id

    def get_for_organization(self, actor_id, organization_id):
        if self.actor is None:
            return None
        if self.actor.id != actor_id or self.organization_id != organization_id:
            return None
        return self.actor


class MemoryUow:
    def __init__(self) -> None:
        self.session = MemorySession()
        self.actors = MemoryActors(
            Actor(
                id="actor-1",
                type=ActorType.DIGITAL_EMPLOYEE,
                identity="employee-1",
            )
        )
        self.authority = MemoryAuthority({"pipeline.code"})
        self.events = MemoryEvents()
        self.task_executions = MemoryExecutions()


class CountingExecutor:
    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}


def _service() -> CapturingService:
    return CapturingService(TaskExecutionService(
        MemoryUow(),
        DictTaskExecutorFactory({"code": CountingExecutor()}),
        runtime_ready=True,
    ))


class CapturingService(TaskExecutionService):
    """A real canonical service that records the requests it receives."""

    def __init__(self, inner: TaskExecutionService) -> None:
        super().__init__(inner.uow, inner.executor_factory, runtime_ready=True)
        self.requests: list[TaskExecutionRequest] = []

    def __enter__(self) -> "CapturingService":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, principal: Principal, request: TaskExecutionRequest):
        self.requests.append(request)
        return super().execute(principal, request)


def _task(workflow_id: str | None) -> QueuedTask:
    meta: dict[str, Any] = {
        "task_type": "code",
        "organization_id": "org-a",
        "actor_id": "actor-1",
    }
    if workflow_id is not None:
        meta["workflow_id"] = workflow_id
    return QueuedTask(task_id="task-1", name="code", metadata=meta)


def test_canonical_execution_carries_the_queues_workflow_edge() -> None:
    service = _service()
    synthesizer = PipelineTaskSynthesizer(
        registry={},
        execution_service_factory=lambda: service,
    )
    synthesizer.register("code", lambda payload: {"ok": True})

    synthesizer.synthesize(_task("wf-1"))

    assert service.requests[0].workflow_id == "wf-1"
    receipt = service.uow.task_executions.get("task-1", "org-a")
    assert receipt.workflow_id == "wf-1"
    assert receipt.status is TaskExecutionStatus.SUCCEEDED


def test_canonical_execution_without_a_workflow_edge_stays_organization_keyed() -> None:
    service = _service()
    synthesizer = PipelineTaskSynthesizer(
        registry={},
        execution_service_factory=lambda: service,
    )
    synthesizer.register("code", lambda payload: {"ok": True})

    synthesizer.synthesize(_task(None))

    assert service.requests[0].workflow_id is None
    receipt = service.uow.task_executions.get("task-1", "org-a")
    assert receipt.workflow_id is None
