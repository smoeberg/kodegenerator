"""The factory's run log: what happens, as it happens.

Every step of a milestone emits an event: a package starts, a coder starts
and finishes, each control stage passes or fails, a package is reworked,
rebuilt, integrated, the full suite runs, an error stops something. Events go
to a local file on the worker (JSON lines plus a readable ``.log`` for
``tail -f``) and, when the worker is registered, to DOR, where the GUI shows
them. Emitting never stops the run: a sink that fails keeps the event for
the next attempt and reports itself in the local log.
"""

from __future__ import annotations

import json
import sys
import threading
import traceback
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from services.tenant_paths import tenant_directory

#: Long text in an event (test output, a traceback) keeps its tail.
TEXT_TAIL = 8000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def tail(text: Any, limit: int = TEXT_TAIL) -> str:
    value = "" if text is None else str(text)
    return (
        value
        if len(value) <= limit
        else f"…[{len(value) - limit} chars cut]\n" + value[-limit:]
    )


class EventSink(Protocol):
    def emit(
        self, kind: str, message: str, *, level: str = "info", **data: Any
    ) -> None: ...


class _Sink:
    """Base: ``bind`` adds context (milestone, sprint, package, role)."""

    def emit(
        self, kind: str, message: str, *, level: str = "info", **data: Any
    ) -> None:
        self.write(record(kind, message, level=level, **data))

    def write(self, event: dict[str, Any]) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def bind(self, **context: Any) -> BoundSink:
        return BoundSink(self, context)


class NullSink(_Sink):
    def write(self, event: dict[str, Any]) -> None:
        return None


class BoundSink(_Sink):
    def __init__(self, inner: _Sink, context: Mapping[str, Any]) -> None:
        self._inner = inner
        self._context = {k: v for k, v in context.items() if v is not None}

    def write(self, event: dict[str, Any]) -> None:
        self._inner.write(
            {**self._context, **{k: v for k, v in event.items() if v is not None}}
        )

    def bind(self, **context: Any) -> BoundSink:
        return BoundSink(self._inner, {**self._context, **context})


CONTEXT_KEYS = ("milestone_id", "sprint", "package", "role")


def record(
    kind: str, message: str, *, level: str = "info", **data: Any
) -> dict[str, Any]:
    context = {k: data.pop(k) for k in CONTEXT_KEYS if k in data}
    return {
        "at": _now(),
        "kind": kind,
        "level": level,
        "message": message,
        **context,
        "data": json.loads(json.dumps(data, default=str)),
    }


class FanoutSink(_Sink):
    def __init__(self, *sinks: _Sink) -> None:
        self._sinks = sinks

    def write(self, event: dict[str, Any]) -> None:
        for sink in self._sinks:
            try:
                sink.write(event)
            except Exception:  # noqa: BLE001 - the run log never stops the run
                print(
                    f"dor-events: {type(sink).__name__} failed: "
                    f"{traceback.format_exc(limit=1).strip()}",
                    file=sys.stderr,
                )


class FileSink(_Sink):
    """``<root>/<org>/<milestone>.jsonl`` and a readable ``<milestone>.log``."""

    def __init__(
        self, root: str | Path, organization_id: str, *, echo: bool = False
    ) -> None:
        self._root = tenant_directory(root, organization_id)
        self._lock = threading.Lock()
        self._echo = echo

    def write(self, event: dict[str, Any]) -> None:
        milestone = str(event.get("milestone_id") or "factory")
        if "/" in milestone or milestone.startswith("."):
            milestone = "factory"
        line = readable(event)
        with self._lock:
            self._root.mkdir(parents=True, exist_ok=True)
            with (self._root / f"{milestone}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
            with (self._root / f"{milestone}.log").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if self._echo:
            print(line, flush=True)


def readable(event: Mapping[str, Any]) -> str:
    where = " ".join(
        f"{k}={event[k]}"
        for k in ("sprint", "package", "role")
        if event.get(k) is not None
    )
    level = str(event.get("level") or "info").upper()
    return f"{event.get('at', '')[:19]} {level:<7} {event.get('kind', ''):<22} {where} | {event.get('message', '')}"


class ApiSink(_Sink):
    """Sends events to DOR; keeps unsent ones and retries with the next event."""

    def __init__(
        self, send: Callable[[list[dict[str, Any]]], None], *, max_pending: int = 5000
    ) -> None:
        self._send = send
        self._pending: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._max = max_pending

    def write(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._pending.append(event)
            del self._pending[: max(0, len(self._pending) - self._max)]
            batch = list(self._pending)
            # If sending fails, FanoutSink reports it and the batch stays pending.
            self._send(batch)
            del self._pending[: len(batch)]

    def flush(self) -> bool:
        with self._lock:
            if not self._pending:
                return True
            batch = list(self._pending)
            try:
                self._send(batch)
            except Exception:  # noqa: BLE001
                return False
            del self._pending[: len(batch)]
            return True


def job_summary(job: Mapping[str, Any] | None) -> dict[str, Any]:
    """What an agent job tells the board: who, how long, how much, what came out."""
    if not job:
        return {}
    agent = job.get("agent") or {}
    provenance = job.get("provenance") or {}
    summary = {
        "role": job.get("role"),
        "tool": agent.get("tool"),
        "brand": agent.get("brand"),
        "model": agent.get("model"),
        "session_id": job.get("session_id") or agent.get("session_id"),
        "prompt_version": job.get("prompt_version"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "usage": job.get("usage"),
        "resources": job.get("resources"),
        "status": provenance.get("status") or job.get("status"),
        "reason": provenance.get("reason"),
        "log_reference": provenance.get("log_reference") or job.get("log_reference"),
        "tests": job.get("tests"),
    }
    try:
        start = datetime.fromisoformat(str(summary["started_at"]))
        end = datetime.fromisoformat(str(summary["finished_at"]))
        summary["seconds"] = round((end - start).total_seconds(), 1)
    except (TypeError, ValueError):
        pass
    return {k: v for k, v in summary.items() if v not in (None, {}, "")}


def finding_summary(findings: Any, limit: int = 20) -> list[dict[str, Any]]:
    keep = (
        "id",
        "severity",
        "cause",
        "source",
        "code",
        "target",
        "issue",
        "requirement_ids",
    )
    return [
        {k: f.get(k) for k in keep if f.get(k) not in (None, [], "")}
        for f in list(findings or [])[:limit]
        if isinstance(f, Mapping)
    ]
