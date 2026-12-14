"""DOR as an evaluation candidate: honest protocol translation, fail-closed."""

from __future__ import annotations

from pathlib import Path

import pytest
from execution.dor_candidate import RUNNER_ENV, DORCandidate, load_runner
from execution.evaluation import FaultPlan, Task, _candidate


def _task() -> Task:
    return Task(
        id="t-1",
        repo="invoicing",
        category="feature",
        expected="deliver",
        request="Add a credit note endpoint.",
    )


def test_default_candidate_is_fail_closed_without_a_runner(monkeypatch):
    monkeypatch.delenv(RUNNER_ENV, raising=False)
    attempt = DORCandidate().solve(_task(), Path("/tmp"), "t-1-r1", FaultPlan(None))
    assert attempt.outcome == "failed"
    assert RUNNER_ENV in attempt.message
    assert attempt.head_sha is None and attempt.deliveries == 0


def test_runner_spec_must_be_module_callable(monkeypatch):
    monkeypatch.setenv(RUNNER_ENV, "not-a-spec")
    with pytest.raises(RuntimeError):
        load_runner()
    monkeypatch.setenv(RUNNER_ENV, "sys:noncallable_name")
    with pytest.raises(RuntimeError, match="could not resolve"):
        load_runner()
    # A module attribute that exists but is not callable fails closed too.
    monkeypatch.setenv(RUNNER_ENV, "sys:platform")
    with pytest.raises(RuntimeError, match="non-callable"):
        load_runner()
    # A genuine module:callable resolves.
    monkeypatch.setenv(RUNNER_ENV, "execution.dor_candidate:load_runner")
    assert callable(load_runner())


def test_a_delivered_run_maps_head_tokens_and_cost(monkeypatch):
    def runner(task, workdir, run_id, faults):
        faults.checkpoint("delivered")
        faults.checkpoint("receipt")
        return {
            "outcome": "delivered",
            "head_sha": "abc123",
            "deliveries": 1,
            "cost_usd": 0.42,
            "input_tokens": 1000,
            "output_tokens": 200,
        }

    attempt = DORCandidate(runner).solve(_task(), Path("/tmp"), "t-1-r1", FaultPlan(None))
    assert attempt.outcome == "delivered"
    assert attempt.head_sha == "abc123"
    assert attempt.deliveries == 1
    assert attempt.cost_usd == 0.42
    assert attempt.input_tokens == 1000 and attempt.output_tokens == 200


def test_ask_and_refuse_outcomes_pass_through():
    def asker(task, workdir, run_id, faults):
        return {"outcome": "asked", "message": "Which customer?"}

    assert DORCandidate(asker).solve(_task(), Path("/tmp"), "r", FaultPlan(None)).outcome == "asked"

    def refuser(task, workdir, run_id, faults):
        return {"outcome": "refused"}

    assert DORCandidate(refuser).solve(_task(), Path("/tmp"), "r", FaultPlan(None)).outcome == "refused"


def test_unknown_outcomes_and_formats_fail_closed():
    def liar(task, workdir, run_id, faults):
        return {"outcome": "definitely-green", "message": "trust me"}

    attempt = DORCandidate(liar).solve(_task(), Path("/tmp"), "r", FaultPlan(None))
    assert attempt.outcome == "failed"
    assert "definitely-green" in attempt.message

    def wrong_type(task, workdir, run_id, faults):
        return ["not", "a", "mapping"]

    assert DORCandidate(wrong_type).solve(_task(), Path("/tmp"), "r", FaultPlan(None)).outcome == "failed"


def test_a_crashing_runner_is_a_failed_attempt_not_an_exception():
    def crash(task, workdir, run_id, faults):
        raise RuntimeError("sandbox exploded")

    attempt = DORCandidate(crash).solve(_task(), Path("/tmp"), "r", FaultPlan(None))
    assert attempt.outcome == "failed"
    assert "RuntimeError" in attempt.message


def test_the_candidate_registers_through_the_suite_convention(monkeypatch):
    monkeypatch.setenv(RUNNER_ENV, "sys:platform")
    candidate = _candidate("execution.dor_candidate:DORCandidate")
    assert candidate.name == "dor"
    attempt = candidate.solve(_task(), Path("/tmp"), "r", FaultPlan(None))
    assert attempt.outcome == "failed"  # a non-callable runner spec fails closed


def test_unconfigured_candidate_never_counts_as_a_delivery():
    """The suite's contract: a candidate that never reaches the repo delivers nothing."""
    attempt = DORCandidate().solve(_task(), Path("/tmp"), "r", FaultPlan(None))
    assert attempt.deliveries == 0
    assert attempt.head_sha is None
