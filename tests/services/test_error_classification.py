"""GAP-39: systematic failure classification tests."""

from __future__ import annotations

import pytest

from services.error_classification import (
    FailureOrigin,
    classify_failure,
    classify_test_failure,
)


def test_completed_test_run_failure_blames_code() -> None:
    verdict = classify_failure(step="tests", status="failed", exit_code=1)

    assert verdict.origin is FailureOrigin.CODE
    assert "exit 1" in verdict.evidence


def test_a_missing_test_tool_is_environment_not_code() -> None:
    verdict = classify_failure(step="tests", status="failed", exit_code=127)

    assert verdict.origin is FailureOrigin.ENVIRONMENT
    assert "exit 127" in verdict.evidence


def test_environment_detail_markers_overrule_the_code_verdict() -> None:
    verdict = classify_failure(
        step="tests", status="failed", exit_code=1, detail="OSError: disk full"
    )

    assert verdict.origin is FailureOrigin.ENVIRONMENT


def test_timed_out_and_error_test_runs_are_environment() -> None:
    assert (
        classify_failure(step="tests", status="timed_out", exit_code=None).origin
        is FailureOrigin.ENVIRONMENT
    )
    assert (
        classify_failure(
            step="tests", status="error", detail="make: not found"
        ).origin
        is FailureOrigin.ENVIRONMENT
    )


def test_a_coder_that_exits_nonzero_is_an_agent_failure() -> None:
    verdict = classify_failure(step="coder", status="failed", exit_code=2)

    assert verdict.origin is FailureOrigin.AGENT
    assert "exited 2" in verdict.evidence


def test_infrastructure_steps_are_environment() -> None:
    for step in ("workspace", "git", "forgejo", "network", "runtime"):
        assert (
            classify_failure(step=step, status="error", detail="connection refused").origin
            is FailureOrigin.ENVIRONMENT
        )


def test_insufficient_signals_stay_unknown() -> None:
    assert classify_failure(step="tests", status=None).origin is FailureOrigin.UNKNOWN
    assert classify_failure(step="mystery").origin is FailureOrigin.UNKNOWN


@pytest.mark.parametrize(
    ("tests", "expected"),
    [
        ({"status": "failed", "exit_code": 1, "reason": "3 failed"}, FailureOrigin.CODE),
        (
            {"status": "timed_out", "exit_code": None, "reason": "900 s"},
            FailureOrigin.ENVIRONMENT,
        ),
        (
            {"status": "error", "exit_code": None, "reason": "not a git repository"},
            FailureOrigin.ENVIRONMENT,
        ),
    ],
)
def test_classify_test_failure_reads_the_gate_dict(tests, expected) -> None:
    assert classify_test_failure(tests).origin is expected
