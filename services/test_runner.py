"""Run a project's own test command inside a workspace (D1, GAP-18/20).

The command is never guessed: it comes from
``services.test_discovery.discover_tests`` or is passed in explicitly.
When nothing is discovered the caller receives ``None`` and must record
the run as ``not_run`` — a missing test command is never treated as a
passing run.

The runner is transport-free: one subprocess in the workspace root with
a timeout, the combined output truncated to a tail suitable for an
immutable agent log.

``run_tests_sandboxed`` is the gate runner for delivered code (GAP-23):
the suite is written by the agent, so it is untrusted and runs through
``execution.check_sandbox.run_isolated`` like every other untrusted
check — never through a bare ``subprocess.run`` with the worker's own
environment.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from services.test_discovery import TestCommand, discover_tests

#: Longest amount of captured output kept for the log.
OUTPUT_TAIL_CHARS = 20000


class TestRunnerError(RuntimeError):
    """Raised when the test command itself cannot be started."""


@dataclass(frozen=True)
class TestRunResult:
    """The outcome of one test run inside a workspace."""

    argv: tuple[str, ...]
    source: str
    status: str  # "passed" | "failed" | "timed_out"
    exit_code: int | None
    duration_seconds: float
    output_tail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "argv": list(self.argv),
            "source": self.source,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 3),
            "output_tail": self.output_tail,
        }


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def run_tests(
    root: str | Path,
    command: TestCommand | None = None,
    *,
    timeout_seconds: int = 900,
    environment: Mapping[str, str] | None = None,
) -> TestRunResult | None:
    """Discover and run the project's tests in ``root``.

    Returns ``None`` when no test command is discovered. A non-zero exit
    is a ``failed`` run, an expired timeout a ``timed_out`` run; both are
    outcomes, not exceptions.
    """
    cmd = command or discover_tests(Path(root))
    if cmd is None:
        return None
    argv = [str(part) for part in cmd.argv]
    started = time.monotonic()
    try:
        result = subprocess.run(
            argv,
            cwd=Path(root),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            env=dict(environment) if environment is not None else None,
        )
    except subprocess.TimeoutExpired as exc:
        output = _as_text(exc.stdout) + _as_text(exc.stderr)
        return TestRunResult(
            tuple(argv),
            cmd.source,
            "timed_out",
            None,
            time.monotonic() - started,
            output[-OUTPUT_TAIL_CHARS:],
        )
    except OSError as exc:
        raise TestRunnerError(f"could not start {argv[0]!r}: {exc}") from exc
    duration = time.monotonic() - started
    output = (result.stdout or "") + (result.stderr or "")
    return TestRunResult(
        tuple(argv),
        cmd.source,
        "passed" if result.returncode == 0 else "failed",
        result.returncode,
        duration,
        output[-OUTPUT_TAIL_CHARS:],
    )


def run_tests_sandboxed(
    root: str | Path,
    command: TestCommand | None = None,
    *,
    timeout_seconds: int = 900,
    adapter_factory: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Run the project's own tests inside the Phase 6 sandbox (GAP-23).

    The suite comes from delivered code and is untrusted, so every run
    goes through ``execution.check_sandbox.run_isolated`` — the same
    control as the fact check and the milestone suite: the worktree is
    the only writable path, the network is unavailable, the process gets
    an explicit minimal environment (never the worker's own), and
    resource limits apply. ``DOR_CHECK_SANDBOX=off`` (development and
    tests only) still runs with a scrubbed environment, and every
    result records which isolation it ran under in ``sandbox``.

    A sandbox that cannot start fails closed: the result is a ``failed``
    run, never a pass. Returns ``None`` when no test command is
    discovered — the caller records ``not_run``.
    """
    from execution.check_sandbox import run_isolated

    root = Path(root)
    cmd = command or discover_tests(root)
    if cmd is None:
        return None
    argv = [str(part) for part in cmd.argv]
    kwargs: dict[str, Any] = {}
    if adapter_factory is not None:
        kwargs["adapter_factory"] = adapter_factory
    started = time.monotonic()
    result = run_isolated("package_test_gate", argv, root, timeout_seconds, **kwargs)
    duration = time.monotonic() - started
    output = result.get("output") or ""
    status = result.get("status") or "failed"
    if status != "passed" and "execution exceeded wall-time limit" in output:
        status = "timed_out"
    return {
        "argv": argv,
        "source": cmd.source,
        "status": status,
        "exit_code": result.get("exit_code"),
        "duration_seconds": round(duration, 3),
        "output_tail": output[-OUTPUT_TAIL_CHARS:],
        "sandbox": result.get("sandbox", "none"),
    }


def run_tests_as_dict(
    root: str | Path,
    *,
    timeout_seconds: int = 900,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """``run_tests`` mapped to a log-friendly dict (None → not run)."""
    result = run_tests(
        root, timeout_seconds=timeout_seconds, environment=environment
    )
    return result.as_dict() if result else None
