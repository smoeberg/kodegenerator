"""Structured test results drive the regression attribution (GAP-21).

The external audit flagged that the 20 000-character output tail was the
only data source for failing-test ids: a large suite could push ids out
of the tail and misattribute failures. These tests prove the complete
failing-id list now comes from pytest's JUnit XML report, that the
worktree stays clean, and that the regression comparison prefers the
structured ids over the truncated tail.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from execution.regression_report import regression_report
from phase6.execution.sandbox import ExecutionOutcome
from services import test_runner
from services.test_discovery import TestCommand

PASSING = "def test_ok():\n    assert True\n"
FAILING = "def test_broken():\n    assert False, 'the patch broke this'\n"


def _pytest_project(tmp_path: Path) -> Path:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_a.py").write_text(PASSING + "\n\n" + FAILING)
    return tmp_path


def test_run_tests_captures_the_complete_failing_id_list(tmp_path):
    root = _pytest_project(tmp_path)

    command = TestCommand((sys.executable, "-m", "pytest"), "pytest.ini")

    result = test_runner.run_tests(root, command)

    assert result is not None
    assert result.status == "failed"
    assert result.failed_tests == ["test_a.py::test_broken"]
    # The structured report file never lands in the workspace.
    assert not any("junit" in p.name for p in root.iterdir())
    assert result.as_dict()["failed_tests"] == ["test_a.py::test_broken"]


def test_the_sandboxed_gate_captures_ids_and_keeps_the_worktree_clean(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DOR_ENV", "test")
    monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")
    root = _pytest_project(tmp_path)

    command = TestCommand((sys.executable, "-m", "pytest"), "pytest.ini")

    result = test_runner.run_tests_sandboxed(root, command)

    assert result is not None
    assert result["status"] == "failed"
    assert result["failed_tests"] == ["test_a.py::test_broken"]
    assert result["sandbox"] == "none"
    assert not any("junit" in p.name or "results" in p.name for p in root.iterdir())


def test_the_sandbox_scratch_path_is_the_only_extra_writable_location(
    tmp_path, monkeypatch
):
    """The junit report directory is handed to the sandbox explicitly."""
    monkeypatch.delenv("DOR_CHECK_SANDBOX", raising=False)
    captured: dict = {}

    class FakeAdapter:
        adapter_id = "fake-bwrap"

        def execute(self, spec):
            captured["writable"] = spec.writable_paths
            return SimpleNamespace(
                outcome=ExecutionOutcome.SUCCEEDED,
                exit_code=0,
                output="ok",
                error="",
                adapter_id="fake-bwrap",
            )

    command = TestCommand((sys.executable, "-m", "pytest"), "pytest.ini")
    result = test_runner.run_tests_sandboxed(
        tmp_path, command, adapter_factory=lambda executables, roots: FakeAdapter()
    )

    assert result["status"] == "passed"
    # A fake adapter never ran pytest, so no structured report exists.
    assert result["failed_tests"] is None
    assert captured["writable"][0] == str(tmp_path.resolve())
    scratch = captured["writable"][1]
    assert scratch.startswith(tempfile.gettempdir())
    assert len(captured["writable"]) == 2


def test_regression_prefers_structured_ids_over_the_truncated_tail():
    """Ids lost from the tail can no longer flip the attribution."""
    before = {
        "status": "failed",
        "failed_tests": ["tests/test_old.py::test_old"],
        "output_tail": "",
    }
    after = {
        "status": "failed",
        # The tail truncated this run: only an unrelated stale id remains
        # in the text, while the structured report holds the truth.
        "failed_tests": [
            "tests/test_old.py::test_old",
            "tests/test_new.py::test_broken",
        ],
        "output_tail": "FAILED tests/test_dropped_by_truncation.py::test_x - boom",
    }

    report = regression_report(before, after)

    assert report["classification"] == "regression"
    assert report["newly_failing"] == ["tests/test_new.py::test_broken"]
    assert report["still_failing"] == ["tests/test_old.py::test_old"]
    assert (
        "tests/test_dropped_by_truncation.py::test_x"
        not in report["after"]["failing"]
    )


def test_regression_falls_back_to_tail_parsing_without_structured_data():
    """Old run records without ``failed_tests`` keep their behaviour."""
    before = {
        "status": "failed",
        "output_tail": "FAILED tests/test_a.py::test_old - x",
    }
    after = {
        "status": "failed",
        "output_tail": "FAILED tests/test_a.py::test_old - x",
    }

    report = regression_report(before, after)

    assert report["classification"] == "inherited"
    assert report["still_failing"] == ["tests/test_a.py::test_old"]


def test_a_non_pytest_command_has_no_structured_list(tmp_path):
    """``make test`` and friends keep the tail as their only source."""
    command = TestCommand(
        (sys.executable, "-c", "import sys; sys.exit(1)"), "explicit"
    )

    result = test_runner.run_tests(tmp_path, command)

    assert result is not None
    assert result.status == "failed"
    assert result.failed_tests is None


def test_a_hostile_junit_report_is_rejected_by_the_parser(tmp_path):
    """The report comes from the untrusted suite, so entity tricks fail.

    ``defusedxml`` raises on entity expansion; the runner must answer
    with ``None`` so attribution falls back to the output tail instead
    of crashing the run or trusting attacker-shaped data.
    """
    report = tmp_path / "results.xml"
    report.write_text(
        '<?xml version="1.0"?>'
        '<!DOCTYPE testsuite [<!ENTITY a "AAAAAAAAAAAAAAAAAAAA">]>'
        '<testsuite name="x"><testcase name="&a;&a;&a;&a;&a;" '
        'classname="t"/></testsuite>',
        encoding="utf-8",
    )

    assert test_runner._pytest_failure_ids(report) is None
