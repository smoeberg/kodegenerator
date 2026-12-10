"""The worker carries out what the board decides in the GUI.

``python -m execution.first_run follow`` runs on the worker host, where git
and the coding agents are. It claims the board's commands from DOR one at a
time (run a sprint, review a sprint, finish the milestone, approve it),
verifies the pipeline from DOR before each, carries the command out with the
board member who asked as the actor, and records the outcome. Every step is
in the run log, so the GUI shows the command, its effect and its result.
"""

from __future__ import annotations

import os
import time
import traceback
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from execution.factory_events import tail
from services.factory_api_client import FactoryApi, FactoryApiError


class FollowError(RuntimeError):
    pass


class PipelineNotFound(LookupError):
    pass


def pipeline_snapshot(
    dor: Any, organization_id: str, workflow_id: str
) -> dict[str, Any]:
    """The pipeline's status and gates, read from DOR in-process.

    The same answer ``/pipeline/{id}`` and ``/api/v1/pipeline-gates/{id}``
    give a member, so ``first_run.verified_pipeline`` checks it the same way.
    """
    from api.endpoints.pipeline import (
        _create_pipeline_orchestrator,
        _workflow_for_organization,
    )
    from api.schemas.pipeline import PipelineStatusResponse

    orchestrator = _create_pipeline_orchestrator(dor, organization_id)
    # The worker is its own process: its orchestrator holds the pipelines as
    # they were when it was built. Read what the API has decided since.
    refresh(orchestrator)
    try:
        workflow = _workflow_for_organization(
            orchestrator, workflow_id, organization_id
        )
        pipeline = PipelineStatusResponse(
            **orchestrator.get_pipeline_status(workflow_id)
        ).model_dump(mode="json")
    except (AttributeError, LookupError, ValueError) as exc:
        # An id the registry does not hold is not a pipeline of this organization.
        raise PipelineNotFound(workflow_id) from exc
    except Exception as exc:  # the endpoint raises HTTPException for other orgs
        if type(exc).__name__ == "HTTPException":
            raise PipelineNotFound(workflow_id) from exc
        raise
    pending = {
        t.gate_id
        for t in workflow.transitions
        if t.from_state == workflow.current_state and t.gate_id
    }
    gates = [
        {
            "id": gate.id,
            "name": gate.name,
            "description": gate.description,
            "resolved": gate.decision_id is not None,
            "pending": gate.id in pending and gate.decision_id is None,
        }
        for gate in workflow.gates
    ]
    return {"pipeline": pipeline, "gates": gates}


def refresh(orchestrator: Any) -> None:
    """In the factory worker, reload the pipelines from their shared store.

    The API process changes and persists them itself, so only a separate
    process (the factory worker) needs to read them again.
    """
    if os.getenv("DOR_RUNTIME_ROLE", "").strip().lower() != "factory-worker":
        return
    if getattr(orchestrator, "_state_store", None) is not None:
        orchestrator._restore()


def organization_pipelines(dor: Any, organization_id: str) -> list[dict[str, Any]]:
    """Every pipeline of the organization with its context, freshly read."""
    from api.endpoints.pipeline import _create_pipeline_orchestrator

    orchestrator = _create_pipeline_orchestrator(dor, organization_id)
    refresh(orchestrator)
    result = []
    for workflow in list(orchestrator._workflows.values()):
        metadata = dict(workflow.metadata or {})
        context = dict(workflow.context or {})
        owner = metadata.get("organization_id") or context.get("organization_id")
        if owner != organization_id:
            continue
        result.append(
            {
                "workflow_id": workflow.id,
                "updated_at": workflow.updated_at.isoformat(),
                "state": getattr(workflow.current_state, "value", str(workflow.current_state)),
                "context": context,
            }
        )
    return result


class SnapshotPipelineApi:
    """``first_run.Api``'s two pipeline reads, answered from a snapshot function."""

    def __init__(self, snapshot: Callable[[str], Mapping[str, Any]]) -> None:
        self._snapshot = snapshot

    def call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        workflow_id = path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if method != "GET" or not path.startswith(
            ("/pipeline/", "/api/v1/pipeline-gates/")
        ):
            raise FollowError(f"the worker does not call {method} {path}")
        try:
            data = self._snapshot(workflow_id)
        except PipelineNotFound:
            return 404, None
        return 200, data["pipeline"] if path.startswith("/pipeline/") else data["gates"]


class WorkerPipelineApi(SnapshotPipelineApi):
    """The pipeline reads through a host worker's own identity (HTTP)."""

    def __init__(self, api: FactoryApi) -> None:
        def snapshot(workflow_id: str) -> Mapping[str, Any]:
            try:
                return api.call("GET", f"/pipelines/{workflow_id}")
            except FactoryApiError as exc:
                if exc.status == 404:
                    raise PipelineNotFound(workflow_id) from exc
                raise

        super().__init__(snapshot)


def _workflow_of(command: Mapping[str, Any], runner: Any, default: str | None) -> str:
    if command["kind"] in {"start", "take_change"}:
        return str(command["payload"]["workflow_id"])
    state = runner._store.get(command["milestone_id"])
    workflow_id = state.get("workflow_id") or default
    if not workflow_id:
        raise FollowError(
            f"milestone {command['milestone_id']} does not name its pipeline"
        )
    return str(workflow_id)


def execute(
    command: Mapping[str, Any],
    *,
    runner: Any,
    coder: Any,
    source: Mapping[str, Any],
    workflow_id: str,
    organization_id: str,
    backup_dir: str | None = None,
) -> str:
    """Carry out one command; returns what happened, in a sentence."""
    plan = source["work_plan"]
    milestone = str(plan["milestone_id"])
    if command["milestone_id"] != milestone:
        raise FollowError(
            f"the command is for {command['milestone_id']}, the pipeline's milestone is {milestone}"
        )
    kind, payload, actor = command["kind"], command["payload"], command["requested_by"]
    if kind == "start":
        runner.start(
            plan,
            requirements_fingerprint=source["binding"]["kravspec fingerprint (plan)"],
            actor=actor,
            review_mode=payload.get("review_mode") or "daily",
        )
        state = runner._store.get(milestone)
        state["workflow_id"] = workflow_id
        runner._store.put(state)
        return (
            f"milestone {milestone} startet på main; "
            f"{len(state.get('sprint_plan') or [])} sprints planlagt"
        )
    if kind == "run_sprint":
        number = int(payload["sprint"])
        state = runner.start_sprint(milestone, number, actor=actor)
        if state["sprints"][-1]["status"] == "started":
            state = runner.run_sprint(
                milestone,
                number,
                plan,
                source["contracts"],
                source["requirements"],
                coder=coder,
                fresh_coder=None,
                execution_id=workflow_id,
                organization_id=organization_id,
                actor_id=actor,
                architecture=source["architecture"],
                workflow_id=workflow_id,
            )
        last = state["sprints"][-1]
        return f"sprint {number}: {last['status']}" + (
            f"; undtagelser: {', '.join(last.get('exceptions') or [])}"
            if last.get("exceptions")
            else ""
        )
    if kind == "review_sprint":
        state = runner.review_sprint(
            milestone,
            int(payload["sprint"]),
            payload["decision"],
            reviewer=actor,
            note=payload.get("note") or "",
        )
        return f"sprint {payload['sprint']}: {state['sprints'][-1]['status']}"
    if kind == "finish":
        state = runner.finish(
            milestone,
            source["contracts"],
            source["requirements"],
            organization_id=organization_id,
            actor_id=actor,
            architecture=source["architecture"],
        )
        review = state.get("milestone_review") or {}
        return (
            f"milestone {state['status']}; afsluttende kontrol {review.get('status')}"
            + (f" ({review.get('reason')})" if review.get("reason") else "")
        )
    if kind == "approve":
        state = runner.approve(milestone, approver=actor)
        return f"milestone {state['status']} af {actor}"
    if kind == "take_change":
        # Decision 49: the change pipeline's plan, verified like any other
        # (approved baseline, approved contracts), applies at the next sprint start.
        runner.take_plan(
            milestone,
            plan,
            workflow_id=workflow_id,
            requirements_fingerprint=source["binding"]["kravspec fingerprint (plan)"],
            actor=actor,
        )
        return (
            f"ændringen fra pipeline {workflow_id[:8]} er registreret i {milestone}; "
            f"{len(plan.get('packages') or [])} pakker gælder fra næste sprintstart"
        )
    if kind == "merge":
        main_sha = merge_to_main(runner, milestone)
        state = runner.mark_merged(
            milestone,
            main_sha=main_sha,
            actor=actor,
            backup_dir=backup_dir or os.getenv("DOR_BACKUP_DIR", "./var/backup"),
        )
        return f"flettet til main {main_sha[:12]}; known-good tag og backup taget"
    raise FollowError(f"unknown command {kind}")


def merge_to_main(runner: Any, milestone_id: str) -> str:
    """Fast-forward the project's ``main`` to the approved milestone head.

    The factory keeps the project's repository itself; the approved milestone
    becomes ``main`` only as a fast-forward, so nothing on ``main`` is lost.
    """
    state = runner._store.get(milestone_id)
    if state.get("status") != "approved":
        raise FollowError("only an approved milestone is merged")
    head = str(state["approved_head_sha"])
    workspaces = runner._workspaces
    main = workspaces.resolve("refs/heads/main")
    if main != head and not workspaces.is_ancestor(main, head):
        raise FollowError("main moved since the approval; finish the milestone again")
    if main != head:
        workspaces.update_ref("refs/heads/main", head, main)
    return head


class CommandQueue(Protocol):
    def abandon(self) -> list[str]: ...

    def claim(self) -> Mapping[str, Any] | None: ...

    def finish(self, command_id: str, status: str, outcome: str) -> None: ...


class ApiQueue:
    """The command queue through a host worker's identity (HTTP)."""

    def __init__(self, api: FactoryApi) -> None:
        self._api = api

    def abandon(self) -> list[str]:
        return list(self._api.call("POST", "/commands/abandon").get("abandoned") or [])

    def claim(self) -> Mapping[str, Any] | None:
        return self._api.call("POST", "/commands/claim", json_body={}).get("command")

    def finish(self, command_id: str, status: str, outcome: str) -> None:
        self._api.call(
            "POST",
            f"/commands/{command_id}/finish",
            json_body={"status": status, "outcome": outcome[:4000]},
        )


def handle(
    command: Mapping[str, Any],
    queue: CommandQueue,
    *,
    events: Any,
    run: Callable[[Mapping[str, Any]], str],
) -> bool:
    """Carry out one claimed command and record its outcome; True if it succeeded."""
    log = events.bind(milestone_id=command["milestone_id"])
    label = _label(command)
    log.emit(
        "command_started",
        f"{label} bestilt af {command['requested_by']} — arbejderen går i gang",
        command_id=command["command_id"],
        command=command["kind"],
        payload=command["payload"],
        requested_by=command["requested_by"],
    )
    try:
        outcome = run(command)
    except Exception as exc:  # noqa: BLE001 - every failure is reported to the board
        message = f"{type(exc).__name__}: {exc}"
        log.emit(
            "command_failed",
            f"{label} mislykkedes: {message}",
            level="error",
            command_id=command["command_id"],
            traceback=tail(traceback.format_exc()),
        )
        queue.finish(command["command_id"], "failed", message)
        return False
    log.emit(
        "command_finished",
        f"{label}: {outcome}",
        command_id=command["command_id"],
        outcome=outcome,
    )
    queue.finish(command["command_id"], "done", outcome)
    return True


def report_abandoned(queue: CommandQueue, events: Any) -> None:
    abandoned = queue.abandon()
    if abandoned:
        events.emit(
            "commands_abandoned",
            f"{len(abandoned)} kommando(er) blev afbrudt ved arbejderens genstart",
            level="warning",
            milestone_id="factory",
            commands=abandoned,
        )


def follow(
    api: FactoryApi,
    *,
    organization_id: str,
    workflow_id: str | None,
    build: Callable[[], tuple[Any, Any, Any]],
    verify: Callable[[Any, str], Mapping[str, Any]],
    interval: float = 10.0,
    once: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """A host worker: claim and carry out commands until stopped.

    ``build`` returns (runner, coder, events); ``verify`` is
    ``first_run.verified_pipeline``. Returns the number of commands handled.
    """
    runner, coder, events = build()
    reader = WorkerPipelineApi(api)
    queue = ApiQueue(api)
    report_abandoned(queue, events)

    def run(command: Mapping[str, Any]) -> str:
        workflow = _workflow_of(command, runner, workflow_id)
        return execute(
            command,
            runner=runner,
            coder=coder,
            source=verify(reader, workflow),
            workflow_id=workflow,
            organization_id=organization_id,
        )

    handled = 0
    while True:
        command = queue.claim()
        if not command:
            if once:
                return handled
            sleep(interval)
            continue
        handled += 1
        handle(command, queue, events=events, run=run)


def _label(command: Mapping[str, Any]) -> str:
    payload = command.get("payload") or {}
    return {
        "start": "Start milestonen",
        "run_sprint": f"Kør sprint {payload.get('sprint')}",
        "review_sprint": f"Sprint {payload.get('sprint')}: {payload.get('decision')}",
        "finish": "Afslut milestonen",
        "approve": "Godkend milestonen",
        "merge": "Flet til main",
        "take_change": "Tag ændringen i brug",
    }.get(command.get("kind"), str(command.get("kind")))
