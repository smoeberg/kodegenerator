"""Tests for running a project's own tests inside a workspace (D1, GAP-18)."""

from pathlib import Path

import pytest

from services.test_discovery import TestCommand
from services.test_runner import TestRunnerError, run_tests


def makefile_test(root: Path, body: str = "exit 0") -> None:
    (root / "Makefile").write_text(f"test:\n\t{body}\n")


def test_returns_none_when_no_command_is_discovered(tmp_path: Path) -> None:
    assert run_tests(tmp_path) is None


def test_reports_a_passing_run(tmp_path: Path) -> None:
    makefile_test(tmp_path)
    result = run_tests(tmp_path)
    assert result is not None
    assert result.status == "passed"
    assert result.exit_code == 0
    assert result.argv == ("make", "test")
    assert result.source == "Makefile: test target"
    assert result.duration_seconds >= 0


def test_reports_a_failing_run_as_an_outcome(tmp_path: Path) -> None:
    makefile_test(tmp_path, "exit 3")
    result = run_tests(tmp_path)
    assert result is not None
    assert result.status == "failed"
    assert result.exit_code != 0
    assert "Error 3" in result.output_tail
    assert "output_tail" in result.as_dict()


def test_reports_a_timed_out_run(tmp_path: Path) -> None:
    makefile_test(tmp_path, "sleep 5")
    result = run_tests(tmp_path, timeout_seconds=1)
    assert result is not None
    assert result.status == "timed_out"
    assert result.exit_code is None


def test_explicit_command_skips_discovery(tmp_path: Path) -> None:
    result = run_tests(
        tmp_path, TestCommand(("true",), "explicit"), timeout_seconds=10
    )
    assert result is not None
    assert result.status == "passed"
    assert result.argv == ("true",)


def test_output_tail_is_truncated(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test:\n\tpython3 -c \"print('x' * 60000)\"\n")
    result = run_tests(tmp_path)
    assert result is not None
    assert len(result.output_tail) <= 20000
    assert result.output_tail


def test_unstartable_command_raises(tmp_path: Path) -> None:
    with pytest.raises(TestRunnerError):
        run_tests(
            tmp_path,
            TestCommand(("/nonexistent-binary-xyz",), "explicit"),
        )
