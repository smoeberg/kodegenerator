"""The run timeline read-model (D1, GAP-34/40/41/42).

One bot attempt per row, built purely from the recorded run events —
nothing is recomputed or interpreted. An attempt without a closing
decision is returned as an open attempt, so a crashed run is still
visible. Shared by the API endpoint and the acceptance test, so what
the board sees is exactly what the run produced.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def run_timeline(events: Iterable[Mapping[str, Any]], milestone_id: str) -> dict[str, Any]:
    """One row per bot attempt, in the order they started.

    Attempt rows are tracked per (package, attempt): packages run in
    parallel, so a later package's ``coder_started`` must not detach the
    events of a still-running earlier one.
    """
    attempts: list[dict[str, Any]] = []
    open_rows: dict[tuple[Any, Any], dict[str, Any]] = {}
    for event in events:
        data = event.get("data") or {}
        kind = event.get("kind")
        attempt = data.get("attempt")
        if kind == "coder_started":
            row = {
                "package": event.get("package"),
                "sprint": event.get("sprint"),
                "attempt": attempt,
                "attempt_kind": data.get("attempt_kind"),
                "agent": data.get("agent"),
                "model": data.get("model"),
                "started_at": event.get("at"),
                "status": None,
                "reason": None,
                "branch": None,
                "head_sha": None,
                "log_reference": None,
                "coder_seconds": None,
                "resources": None,
                "tests": None,
                "decision": None,
                "decision_reason": None,
                "finished_at": None,
            }
            attempts.append(row)
            open_rows[(event.get("package"), attempt)] = row
            continue
        current = open_rows.get((event.get("package"), attempt))
        if current is None:
            continue
        if kind == "coder_finished":
            job = data.get("job") or {}
            current.update(
                status=data.get("status"),
                reason=data.get("reason"),
                branch=data.get("branch"),
                head_sha=data.get("head_sha"),
                log_reference=data.get("log_reference"),
                coder_seconds=job.get("seconds"),
                resources=job.get("resources"),
                tests=job.get("tests"),
                finished_at=event.get("at"),
            )
        elif kind == "tests_finished":
            current["tests"] = {
                key: data.get(key)
                for key in (
                    "status",
                    "argv",
                    "source",
                    "exit_code",
                    "duration_seconds",
                    "reason",
                )
                if data.get(key) is not None
            }
            current["finished_at"] = event.get("at")
        elif kind == "decision":
            current["decision"] = data.get("decision")
            current["decision_reason"] = data.get("reason")
            current["finished_at"] = event.get("at")
            open_rows.pop((event.get("package"), attempt), None)
    return {"milestone_id": milestone_id, "attempts": attempts}
