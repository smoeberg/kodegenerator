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

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from defusedxml import ElementTree, DefusedXmlException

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
    #: Complete failing test ids from the structured report, when the
    #: command produced one. ``None`` means no structured data exists and
    #: consumers fall back to parsing the output tail.
    failed_tests: list[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "argv": list(self.argv),
            "source": self.source,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 3),
            "output_tail": self.output_tail,
            "failed_tests": (
                list(self.failed_tests) if self.failed_tests is not None else None
            ),
        }


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _is_pytest_command(argv: Sequence[str]) -> bool:
    """Whether the command is pytest (and can carry ``--junitxml``)."""
    if not argv:
        return False
    if "pytest" in Path(argv[0]).name.lower():
        return True
    return "-m" in argv and "pytest" in argv


def _pytest_failure_ids(xml_path: Path | None) -> list[str] | None:
    """Exact failing nodeids from a pytest JUnit XML report.

    The report is produced by the untrusted suite itself, so it is
    parsed with ``defusedxml`` — entity expansion and other XML attacks
    are rejected and the consumer falls back to the output tail.

    ``None`` means the report is missing or unreadable — the consumer
    then falls back to parsing the output tail. The nodeid is rebuilt
    from the testcase's file attribute, or from the dotted classname
    when the report does not carry one, so ids match pytest's own
    ``path::Class::name`` form and can be compared across runs.
    """
    if xml_path is None:
        return None
    try:
        tree = ElementTree.parse(xml_path)
    except (OSError, ElementTree.ParseError, DefusedXmlException):
        return None
    root = tree.getroot()
    if root is None:
        return None
    ids: list[str] = []
    for testcase in root.iter("testcase"):
        if testcase.find("failure") is None and testcase.find("error") is None:
            continue
        file_attr = testcase.get("file")
        classname = testcase.get("classname") or ""
        name = testcase.get("name") or ""
        parts = classname.split(".") if classname else []
        if file_attr:
            tail: list[str] = []
            for i in range(len(parts)):
                if "/".join(parts[: i + 1]) + ".py" == file_attr:
                    tail = parts[i + 1 :]
                    break
            ids.append("::".join([file_attr, *tail, name]))
            continue
        # Classname-only form: the leading lowercase parts are the module
        # path; the first CamelCase part starts the class chain.
        module_end = len(parts)
        for i, part in enumerate(parts):
            if part[:1].isupper():
                module_end = i
                break
        module_parts = parts[:module_end]
        module = "/".join(module_parts) + ".py" if module_parts else classname
        ids.append(
            "::".join(part for part in (module, *parts[module_end:], name) if part)
        )
    return sorted(set(ids))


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

    A pytest command additionally writes a JUnit XML report to a temp
    file, and the result carries the complete failing-id list from it
    (``failed_tests``) — the truncated output tail is never the only
    data source for failure attribution (GAP-21). The report file lives
    outside the workspace and is always cleaned up.
    """
    cmd = command or discover_tests(Path(root))
    if cmd is None:
        return None
    argv = [str(part) for part in cmd.argv]
    junit_path: Path | None = None
    if _is_pytest_command(argv) and "--junitxml" not in argv:
        handle, name = tempfile.mkstemp(prefix="dor-junit-", suffix=".xml")
        os.close(handle)
        junit_path = Path(name)
        argv = argv + ["--junitxml", str(junit_path)]
    started = time.monotonic()
    try:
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
                failed_tests=_pytest_failure_ids(junit_path),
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
            failed_tests=_pytest_failure_ids(junit_path),
        )
    finally:
        if junit_path is not None:
            junit_path.unlink(missing_ok=True)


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

    Like ``run_tests``, a pytest command writes its JUnit XML report to
    a scratch directory outside the worktree and the result carries the
    complete ``failed_tests`` list from it.
    """
    from execution.check_sandbox import run_isolated

    root = Path(root)
    cmd = command or discover_tests(root)
    if cmd is None:
        return None
    argv = [str(part) for part in cmd.argv]
    results_dir: str | None = None
    junit_path: Path | None = None
    if _is_pytest_command(argv) and "--junitxml" not in argv:
        # The structured report is written outside the worktree; the
        # sandbox gets exactly that extra scratch path and nothing else,
        # so the workspace the gate attests stays byte-for-byte clean.
        results_dir = tempfile.mkdtemp(prefix="dor-test-results-")
        junit_path = Path(results_dir) / "results.xml"
        argv = argv + ["--junitxml", str(junit_path)]
    kwargs: dict[str, Any] = {}
    if adapter_factory is not None:
        kwargs["adapter_factory"] = adapter_factory
    if results_dir is not None:
        kwargs["extra_writable_paths"] = (results_dir,)
    started = time.monotonic()
    try:
        result = run_isolated(
            "package_test_gate", argv, root, timeout_seconds, **kwargs
        )
        failure_ids = _pytest_failure_ids(junit_path)
    finally:
        if results_dir is not None:
            shutil.rmtree(results_dir, ignore_errors=True)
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
        "failed_tests": failure_ids,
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
