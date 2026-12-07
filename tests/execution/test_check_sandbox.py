"""Delivered code runs in the sandbox, and without one the check fails closed."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from execution.check_sandbox import CheckSandboxError, run_isolated, sandbox_mode
from phase6.execution.process import ProcessSandboxUnavailable
from phase6.execution.sandbox import ExecutionOutcome, ExecutionResult

pytestmark = pytest.mark.check_sandbox


class FakeAdapter:
    adapter_id = "bubblewrap-process"

    def __init__(self, outcome=ExecutionOutcome.SUCCEEDED, exit_code=0):
        self.specs = []
        self.outcome, self.exit_code = outcome, exit_code

    def execute(self, spec):
        self.specs.append(spec)
        return ExecutionResult(
            spec.execution_id,
            self.adapter_id,
            self.outcome,
            "1 passed",
            None if self.outcome is ExecutionOutcome.SUCCEEDED else "boom",
            self.exit_code,
        )


def test_required_is_the_default_and_unknown_modes_fail(monkeypatch) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    assert sandbox_mode() == "required"
    monkeypatch.setenv("DOR_CHECK_SANDBOX", "maybe")
    with pytest.raises(CheckSandboxError):
        sandbox_mode()


def test_a_check_runs_in_the_sandbox_with_only_the_worktree_writable(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    adapter = FakeAdapter()
    result = run_isolated(
        "tests",
        [sys.executable, "-m", "pytest", "-q"],
        tmp_path,
        60,
        adapter_factory=lambda exe, roots: adapter,
    )
    assert (result["status"], result["sandbox"]) == ("passed", "bubblewrap-process")
    assert isinstance(result["duration_seconds"], float) and result["duration_seconds"] >= 0
    [spec] = adapter.specs
    worktree = str(tmp_path.resolve())
    assert spec.writable_paths == (worktree,) and spec.working_directory == worktree
    assert spec.network_allowlist == ()
    assert dict(spec.environment)["HOME"] == worktree
    assert not any(k.endswith(("API_KEY", "TOKEN")) for k, _ in spec.environment)
    failed = run_isolated(
        "tests",
        [sys.executable],
        tmp_path,
        60,
        adapter_factory=lambda e, r: FakeAdapter(ExecutionOutcome.FAILED, 1),
    )
    assert (failed["status"], failed["exit_code"]) == ("failed", 1)


def test_without_bubblewrap_the_check_fails_closed(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)

    class Missing(FakeAdapter):
        def execute(self, spec):
            raise ProcessSandboxUnavailable(
                "bubblewrap (bwrap) is required for process isolation"
            )

    marker = tmp_path / "ran"
    result = run_isolated(
        "tests",
        [sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
        tmp_path,
        60,
        adapter_factory=lambda e, r: Missing(),
    )
    assert result["status"] == "failed" and result["sandbox"] == "unavailable"
    assert "sandbox required" in result["output"]
    assert not marker.exists()  # never ran unsandboxed


def test_off_runs_unsandboxed_only_in_explicit_development_or_test(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")
    monkeypatch.setenv("DOR_ENV", "test")
    result = run_isolated("tests", [sys.executable, "-c", "print('hi')"], tmp_path, 60)
    assert (result["status"], result["sandbox"]) == ("passed", "none")
    assert isinstance(result["duration_seconds"], float) and result["duration_seconds"] >= 0


@pytest.mark.parametrize("environment", ["production", "staging", ""])
def test_off_is_rejected_outside_explicit_development_or_test(
    monkeypatch, tmp_path, environment
) -> None:
    monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")
    if environment:
        monkeypatch.setenv("DOR_ENV", environment)
    else:
        monkeypatch.delenv("DOR_ENV", raising=False)

    marker = tmp_path / "ran"
    with pytest.raises(CheckSandboxError, match="only when DOR_ENV is explicitly"):
        run_isolated(
            "tests",
            [sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
            tmp_path,
            60,
        )
    assert not marker.exists()


@pytest.mark.skipif(
    shutil.which("bwrap") is None, reason="platform-skip env-01: bubblewrap"
)
def test_real_bubblewrap_has_no_network_and_cannot_write_outside_the_worktree(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    worktree = Path(tmp_path) / "wt"
    worktree.mkdir()
    (worktree / "test_x.py").write_text(
        "import socket, pathlib\n"
        "def test_isolated():\n"
        "    try:\n"
        "        socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
        "        raise AssertionError('network reachable')\n"
        "    except OSError:\n"
        "        pass\n"
        "    assert not pathlib.Path('/etc/passwd').exists()\n"
        "    pathlib.Path('ok').write_text('1')\n"
    )
    result = run_isolated(
        "tests",
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_x.py"],
        worktree,
        120,
    )
    assert result["status"] == "passed", result["output"]
    assert (worktree / "ok").exists()


ADVERSARIAL = """
import os, sys

def test_memory_is_bounded():
    try:
        block = bytearray(3 * 1024 ** 3)  # 3 GB, above the 2 GB limit
    except MemoryError:
        return
    raise AssertionError("allocated %d bytes beyond the limit" % len(block))

def test_processes_are_bounded():
    children = []
    try:
        for _ in range(200):  # above the limit of 64
            pid = os.fork()
            if pid == 0:
                __import__("time").sleep(5)
                os._exit(0)
            children.append(pid)
    except OSError:
        pass
    finally:
        for pid in children:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
    assert len(children) < 200, "a fork bomb was not stopped"
"""


@pytest.mark.skipif(
    shutil.which("bwrap") is None, reason="platform-skip env-01: bubblewrap"
)
def test_real_bubblewrap_bounds_memory_and_processes(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    worktree = Path(tmp_path) / "wt"
    worktree.mkdir()
    (worktree / "test_adversarial.py").write_text(ADVERSARIAL)
    result = run_isolated(
        "tests",
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "test_adversarial.py",
        ],
        worktree,
        120,
    )
    assert result["status"] == "passed", result["output"]


def test_the_real_sandbox_refuses_to_run_as_root(monkeypatch, tmp_path) -> None:
    """Root ignores the process limit, so untrusted checks never run as root."""
    import execution.check_sandbox as module

    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    result = run_isolated("tests", [sys.executable, "-c", "pass"], tmp_path, 60)
    assert result["sandbox"] == "unavailable" and "root" in result["output"]
