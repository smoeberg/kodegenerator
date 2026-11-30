"""The worker carries out what the board decides in the GUI.

``python -m execution.first_run follow`` runs on the worker host, where git
and the coding agents are. It claims the board's commands from DOR one at a
time (run a sprint, review a sprint, finish the milestone, approve it),
verifies the pipeline from DOR before each, carries the command out with the
board member who asked as the actor, and records the outcome. Every step is
in the run log, so the GUI shows the command, its effect and its result.
"""

from __future__ import annotations

import time
import traceback
from collections.abc import Callable, Mapping
from typing import Any

from execution.factory_events import tail
from services.factory_api_client import FactoryApi, FactoryApiError


class FollowError(RuntimeError):
    pass


class WorkerPipelineApi:
    """``first_run.Api``'s two pipeline reads, answered through the worker's
    own identity, so ``verified_pipeline`` checks the pipeline the same way."""

    def __init__(self, api: FactoryApi) -> None:
        self._api = api

    def call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        workflow_id = path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if method != "GET" or not (
            path.startswith(("/pipeline/", "/api/v1/pipeline-gates/"))
        ):
            raise FollowError(f"the worker does not call {method} {path}")
        try:
            data = self._api.call("GET", f"/pipelines/{workflow_id}")
        except FactoryApiError as exc:
            return exc.status or 500, None
        return 200, data["pipeline"] if path.startswith("/pipeline/") else data["gates"]


def execute(
    command: Mapping[str, Any],
    *,
    runner: Any,
    coder: Any,
    source: Mapping[str, Any],
    workflow_id: str,
    organization_id: str,
) -> str:
    """Carry out one command; returns what happened, in a sentence."""
    plan = source["work_plan"]
    milestone = str(plan["milestone_id"])
    if command["milestone_id"] != milestone:
        raise FollowError(
            f"the command is for {command['milestone_id']}, the pipeline's milestone is {milestone}"
        )
    kind, payload, actor = command["kind"], command["payload"], command["requested_by"]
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
    raise FollowError(f"unknown command {kind}")


def follow(
    api: FactoryApi,
    *,
    organization_id: str,
    workflow_id: str,
    build: Callable[[], tuple[Any, Any, Any]],
    verify: Callable[[WorkerPipelineApi, str], Mapping[str, Any]],
    interval: float = 10.0,
    once: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Claim and carry out commands until stopped (``once``: until none is left).

    ``build`` returns (runner, coder, events); ``verify`` is
    ``first_run.verified_pipeline``. Returns the number of commands handled.
    """
    runner, coder, events = build()
    reader = WorkerPipelineApi(api)
    abandoned = api.call("POST", "/commands/abandon").get("abandoned") or []
    if abandoned:
        events.emit(
            "commands_abandoned",
            f"{len(abandoned)} kommando(er) blev afbrudt ved arbejderens genstart",
            level="warning",
            milestone_id="factory",
            commands=abandoned,
        )
    handled = 0
    while True:
        command = api.call("POST", "/commands/claim", json_body={}).get("command")
        if not command:
            if once:
                return handled
            sleep(interval)
            continue
        handled += 1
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
            source = verify(reader, workflow_id)
            outcome = execute(
                command,
                runner=runner,
                coder=coder,
                source=source,
                workflow_id=workflow_id,
                organization_id=organization_id,
            )
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the board
            message = f"{type(exc).__name__}: {exc}"
            log.emit(
                "command_failed",
                f"{label} mislykkedes: {message}",
                level="error",
                command_id=command["command_id"],
                traceback=tail(traceback.format_exc()),
            )
            _finish(api, command, "failed", message)
            continue
        log.emit(
            "command_finished",
            f"{label}: {outcome}",
            command_id=command["command_id"],
            outcome=outcome,
        )
        _finish(api, command, "done", outcome)


def _finish(
    api: FactoryApi, command: Mapping[str, Any], status: str, outcome: str
) -> None:
    api.call(
        "POST",
        f"/commands/{command['command_id']}/finish",
        json_body={"status": status, "outcome": outcome[:4000]},
    )


def _label(command: Mapping[str, Any]) -> str:
    payload = command.get("payload") or {}
    return {
        "run_sprint": f"Kør sprint {payload.get('sprint')}",
        "review_sprint": f"Sprint {payload.get('sprint')}: {payload.get('decision')}",
        "finish": "Afslut milestonen",
        "approve": "Godkend milestonen",
    }.get(command.get("kind"), str(command.get("kind")))
