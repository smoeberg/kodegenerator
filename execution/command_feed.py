"""Live command feed per milestone run (D1, GAP-35/37).

A pure read-model over the recorded run events: one row per executed
command — the coder agent, the workspace test command and the integrated
milestone suite — with what ran, when, how long it took and how it exited.
Nothing is recomputed from other sources and nothing is interpreted: an
event without its closing counterpart is shown as running, so a hung
command is visible instead of silently missing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def command_feed(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row per command execution, in the order they started."""
    commands: list[dict[str, Any]] = []
    open_agent: dict[tuple, dict[str, Any]] = {}
    open_suite: dict[str, Any] | None = None

    for event in events:
        data = event.get("data") or {}
        kind = event.get("kind")
        attempt = data.get("attempt")

        if kind == "coder_started":
            key = _agent_key(event, attempt)
            row = {
                "kind": "agent",
                "command": data.get("agent"),
                "agent": " · ".join(
                    str(v) for v in (data.get("agent"), data.get("model")) if v
                ),
                "status": "running",
                "started_at": event.get("at"),
                "finished_at": None,
                "duration_seconds": None,
                "exit_code": None,
                "package": event.get("package"),
                "attempt": attempt,
            }
            open_agent[key] = row
            commands.append(row)
        elif kind == "coder_finished":
            agent = open_agent.get(_agent_key(event, attempt))
            if agent is None:
                continue
            job = data.get("job") or {}
            agent.update(
                status=data.get("status") or "finished",
                finished_at=event.get("at"),
                duration_seconds=job.get("seconds"),
            )
        elif kind == "tests_finished":
            agent_row = open_agent.get(_agent_key(event, attempt))
            commands.append(
                {
                    "kind": "test",
                    "command": _test_command(data),
                    "agent": agent_row["agent"] if agent_row else None,
                    "status": data.get("status") or "finished",
                    "started_at": agent_row["finished_at"] if agent_row else None,
                    "finished_at": event.get("at"),
                    "duration_seconds": data.get("duration_seconds"),
                    "exit_code": data.get("exit_code"),
                    "package": event.get("package"),
                    "attempt": attempt,
                }
            )
        elif kind == "suite_started":
            open_suite = {
                "kind": "suite",
                "command": "milestone test suite",
                "agent": None,
                "status": "running",
                "started_at": event.get("at"),
                "finished_at": None,
                "duration_seconds": None,
                "exit_code": None,
                "package": None,
                "attempt": None,
            }
            commands.append(open_suite)
        elif kind == "suite_finished" and open_suite is not None:
            open_suite.update(
                status=data.get("status") or "finished",
                finished_at=event.get("at"),
                exit_code=data.get("exit_code"),
            )
            open_suite = None

    return commands


def _agent_key(event: Mapping[str, Any], attempt: Any) -> tuple:
    return (event.get("package"), attempt)


def _test_command(data: Mapping[str, Any]) -> str | None:
    argv = data.get("argv")
    if argv:
        return " ".join(str(part) for part in argv)
    return data.get("source")


__all__ = ["command_feed"]
