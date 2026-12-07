"""The worker's test gate runs delivered tests inside the sandbox (GAP-23).

Negative security tests: a test process written by an agent must never see
the worker's environment, the network or paths outside its worktree, and a
sandbox that cannot start must reject the run instead of falling back to a
bare subprocess.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

from execution.worker_adapter import WorkerAdapter
from phase6.execution.sandbox import ExecutionOutcome
from services import test_runner
from services.test_discovery import TestCommand as _TestCommand

CANARY_VARIABLE = "DOR_WORKER_SECRET_CANARY"
CANARY_VALUE = "super-secret-worker-credential"


def _echo_canary(tmp_path):
    script = tmp_path / "canary.py"
    script.write_text(
        "import os\n"
        f"print(os.environ.get({CANARY_VARIABLE!r}, '<absent>'))\n"
    )
    return _TestCommand((sys.executable, str(script)), "explicit")


def test_the_gate_spec_isolates_the_worktree_and_the_environment(tmp_path, monkeypatch):
    """The sandbox spec: only the worktree writable, minimal explicit env."""
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    monkeypatch.setenv(CANARY_VARIABLE, CANARY_VALUE)
    captured: dict = {}

    class FakeAdapter:
        adapter_id = "fake-bwrap"

        def execute(self, spec):
            captured["spec"] = spec
            return SimpleNamespace(
                outcome=ExecutionOutcome.SUCCEEDED,
                exit_code=0,
                output="ok",
                error="",
                adapter_id="fake-bwrap",
            )

    def factory(executables, roots):
        captured["executables"] = list(executables)
        captured["roots"] = list(roots)
        return FakeAdapter()

    command = _echo_canary(tmp_path)
    result = test_runner.run_tests_sandboxed(
        tmp_path, command, adapter_factory=factory
    )

    spec = captured["spec"]
    assert spec.writable_paths == (str(tmp_path.resolve()),)
    assert spec.working_directory == str(tmp_path.resolve())
    env = dict(spec.environment)
    assert set(env) == {"HOME", "PYTHONDONTWRITEBYTECODE"}
    assert CANARY_VARIABLE not in env
    assert tuple(spec.argv) == tuple(command.argv)
    assert result["status"] == "passed"
    assert result["sandbox"] == "fake-bwrap"


def test_worker_environment_is_not_inherited_by_the_test_process(
    tmp_path, monkeypatch
):
    """Even the ``off`` mode runs with a scrubbed env: the canary stays away."""
    monkeypatch.setenv("DOR_ENV", "test")
    monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")
    monkeypatch.setenv(CANARY_VARIABLE, CANARY_VALUE)

    result = test_runner.run_tests_sandboxed(tmp_path, _echo_canary(tmp_path))

    assert result["status"] == "passed"
    assert result["sandbox"] == "none"
    assert CANARY_VALUE not in result["output_tail"]
    assert "<absent>" in result["output_tail"]


def test_a_sandbox_that_cannot_start_rejects_the_run(tmp_path, monkeypatch):
    """No bwrap means a failed gate, never an unsandboxed fallback."""
    from phase6.execution.process import ProcessSandboxUnavailable

    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)

    def factory(executables, roots):
        raise ProcessSandboxUnavailable("no bwrap on this host")

    result = test_runner.run_tests_sandboxed(
        tmp_path, _echo_canary(tmp_path), adapter_factory=factory
    )

    assert result["status"] == "failed"
    assert result["exit_code"] is None
    assert result["sandbox"] == "unavailable"
    assert "sandbox required but unavailable" in result["output_tail"]


def test_a_wall_time_expiry_is_a_timed_out_run(tmp_path, monkeypatch):
    """The gate keeps the runner's ``timed_out`` classification."""
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)

    class FakeAdapter:
        adapter_id = "fake-bwrap"

        def execute(self, spec):
            return SimpleNamespace(
                outcome=ExecutionOutcome.TIMED_OUT,
                exit_code=None,
                output="partial output",
                error="execution exceeded wall-time limit",
                adapter_id="fake-bwrap",
            )

    result = test_runner.run_tests_sandboxed(
        tmp_path,
        _echo_canary(tmp_path),
        adapter_factory=lambda executables, roots: FakeAdapter(),
    )

    assert result["status"] == "timed_out"
    assert "execution exceeded wall-time limit" in result["output_tail"]


def test_no_discovered_command_is_not_run(tmp_path):
    """An undiscovered suite stays ``not_run`` — never a pass."""
    assert test_runner.run_tests_sandboxed(tmp_path) is None


def test_the_worker_adapter_default_gate_uses_the_sandboxed_runner(
    tmp_path, monkeypatch
):
    """The adapter's default runner is the sandboxed one, not bare run_tests."""
    recorded: dict = {}

    def fake_sandboxed(root, command=None, **kwargs):
        recorded["root"] = root
        return {"status": "passed", "sandbox": "fake-bwrap"}

    monkeypatch.setattr(test_runner, "run_tests_sandboxed", fake_sandboxed)
    outcome = WorkerAdapter._default_test_runner(tmp_path)

    assert outcome == {"status": "passed", "sandbox": "fake-bwrap"}
    assert recorded["root"] == tmp_path
