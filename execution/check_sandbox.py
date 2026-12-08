"""Run the factory's own checks on delivered code inside a sandbox.

The fact check and the milestone suite run tests that coding agents wrote.
That is untrusted code, so it runs through the Phase 6 Bubblewrap adapter:
an empty root with only the system runtime and the interpreter's
environment read-only, the checked-out worktree as the only writable path,
no network, no host ``/etc``, ``/home`` or ``/root``, and resource limits.

``DOR_CHECK_SANDBOX`` is ``required`` (default) or ``off``. Required fails
closed: without Bubblewrap the check fails and says so; it never falls back
to running unsandboxed. ``off`` is for development and tests only, and every
result records which isolation it ran under.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from phase6.execution.process import BubblewrapProcessAdapter, ProcessSandboxUnavailable
from phase6.execution.sandbox import (
    ExecutionLimits,
    ExecutionOutcome,
    ExecutionSecurityContext,
    ExecutionSpec,
    InvalidExecutionSpec,
)

SANDBOX_ENV = "DOR_CHECK_SANDBOX"
MODES = ("required", "off")
OUTPUT_LIMIT = 8_000


class CheckSandboxError(RuntimeError):
    pass


def sandbox_mode() -> str:
    mode = os.getenv(SANDBOX_ENV, "required").strip().lower() or "required"
    if mode not in MODES:
        raise CheckSandboxError(f"{SANDBOX_ENV} must be one of {MODES}, got {mode!r}")
    if mode == "off":
        # An absent or unknown environment is not proof that this is a safe
        # development process. Production and every unrecognised deployment
        # must retain the sandbox, even if the bypass variable is set.
        environment = os.getenv("DOR_ENV", "").strip().lower()
        if environment not in {"development", "dev", "test", "testing"}:
            raise CheckSandboxError(
                f"{SANDBOX_ENV}=off is permitted only when DOR_ENV is explicitly "
                f"development or test; got {environment or 'unset'!r}"
            )
    return mode


def _truncate(text: str) -> str:
    return text if len(text) <= OUTPUT_LIMIT else "...\n" + text[-OUTPUT_LIMIT:]


def _runtime_roots(executable: str) -> list[str]:
    """The interpreter's own environment (a venv or a non-/usr prefix)."""
    roots = []
    given = Path(executable).absolute()
    for prefix in {sys.prefix, sys.base_prefix}:
        root = Path(prefix).resolve()
        if (
            root != Path("/usr")
            and Path("/usr") not in root.parents
            and (
                given == root
                or root in given.parents
                or root in Path(executable).resolve().parents
            )
        ):
            roots.append(str(root))
    return sorted(set(roots))


AdapterFactory = Callable[[Sequence[str], Sequence[str]], Any]


def _bubblewrap(executables: Sequence[str], roots: Sequence[str]) -> Any:
    if os.geteuid() == 0:
        # RLIMIT_NPROC does not bind root: a fork bomb would not be stopped.
        raise ValueError(
            "untrusted checks never run as root; run DOR as an unprivileged user"
        )
    return BubblewrapProcessAdapter(
        allowed_executables=executables, runtime_roots=roots
    )


def run_isolated(
    name: str,
    command: Sequence[str],
    cwd: Path,
    timeout: int,
    *,
    adapter_factory: AdapterFactory = _bubblewrap,
    extra_writable_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Run one check; the result has the shape the controls expect plus ``sandbox``.

    ``extra_writable_paths`` lets a control give the check a scratch
    location outside the worktree (for example a structured test-result
    file) without making any part of the host writable that the caller
    did not hand over explicitly. The worktree itself stays the only
    project path the check can touch.
    """
    started = time.monotonic()
    mode = sandbox_mode()
    if mode == "off":
        result = {**_unsandboxed(name, command, cwd, timeout), "sandbox": "none"}
        result["duration_seconds"] = round(time.monotonic() - started, 3)
        return result
    try:
        adapter = adapter_factory([command[0]], _runtime_roots(command[0]))
        result = adapter.execute(
            ExecutionSpec(
                execution_id=f"dor-check-{uuid.uuid4().hex}",
                adapter_id=adapter.adapter_id,
                argv=tuple(command),
                security=ExecutionSecurityContext(
                    organization_id="dor-factory",
                    principal_id="dor-factory",
                    actor_id="fact_check",
                ),
                limits=ExecutionLimits(
                    wall_time_seconds=float(timeout),
                    cpu_time_seconds=float(timeout),
                    memory_bytes=2 * 1024**3,
                    process_count=64,
                    output_bytes=1024**2,
                    file_size_bytes=256 * 1024**2,
                    open_file_count=1024,
                ),
                writable_paths=(
                    str(Path(cwd).resolve()),
                    *(str(Path(p).resolve()) for p in extra_writable_paths),
                ),
                working_directory=str(Path(cwd).resolve()),
                environment=(
                    ("HOME", str(Path(cwd).resolve())),
                    ("PYTHONDONTWRITEBYTECODE", "1"),
                ),
            )
        )
    except (ProcessSandboxUnavailable, InvalidExecutionSpec, ValueError) as exc:
        # Fail closed: never fall back to running the delivered code unsandboxed.
        return {
            "name": name,
            "status": "failed",
            "command": list(command),
            "exit_code": None,
            "output": f"sandbox required but unavailable: {exc}",
            "sandbox": "unavailable",
            "duration_seconds": round(time.monotonic() - started, 3),
        }
    return {
        "name": name,
        "status": "passed"
        if result.outcome is ExecutionOutcome.SUCCEEDED
        else "failed",
        "command": list(command),
        "exit_code": result.exit_code,
        "output": _truncate(
            (result.output or "")
            + (
                ""
                if result.outcome is ExecutionOutcome.SUCCEEDED
                else f"\n{result.error or ''}"
            )
        ),
        "sandbox": adapter.adapter_id,
        "duration_seconds": round(time.monotonic() - started, 3),
    }


def _unsandboxed(
    name: str, command: Sequence[str], cwd: Path, timeout: int
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="dor-check-home-") as home:
        env = {
            k: os.environ[k]
            for k in ("PATH", "LANG", "LC_ALL", "TZ")
            if k in os.environ
        }
        env.update(HOME=home, PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0")
        try:
            done = subprocess.run(
                list(command),
                cwd=cwd,
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # TimeoutExpired.stdout is typed str | bytes | None even under
            # text=True; decode whatever arrived before it is formatted.
            stdout = exc.stdout or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", "replace")
            return {
                "name": name,
                "status": "failed",
                "command": list(command),
                "exit_code": None,
                "output": _truncate(f"timed out after {timeout} s\n{stdout}"),
            }
    return {
        "name": name,
        "status": "passed" if done.returncode == 0 else "failed",
        "command": list(command),
        "exit_code": done.returncode,
        "output": _truncate((done.stdout or "") + (done.stderr or "")),
    }
