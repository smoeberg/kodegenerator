"""The before/after regression comparison (D3, GAP-21)."""

from __future__ import annotations

from execution.regression_report import failing_tests, regression_report


def run(status: str, exit_code: int | None, output: str = "") -> dict:
    return {
        "argv": ["make", "test"],
        "source": "Makefile: test target",
        "status": status,
        "exit_code": exit_code,
        "duration_seconds": 1.5,
        "output_tail": output,
    }


def test_the_failing_ids_are_read_from_the_run_output() -> None:
    pytest_tail = (
        "FAILED tests/rules/test_store.py::test_ac_reg_01_1 - AssertionError: 1 != 2\n"
        "ERROR tests/rules/test_store.py::test_ac_reg_01_2 - ImportError: no module\n"
        "1 failed, 1 error in 0.4s\n"
    )
    assert failing_tests(pytest_tail) == [
        "tests/rules/test_store.py::test_ac_reg_01_1",
        "tests/rules/test_store.py::test_ac_reg_01_2",
    ]
    unittest_tail = (
        "FAIL: test_ac_reg_01_1 (tests.rules.test_store.StoreTest)\n"
        "ERROR: test_helper\n"
    )
    assert failing_tests(unittest_tail) == [
        "test_helper",
        "tests.rules.test_store.StoreTest.test_ac_reg_01_1",
    ]
    assert failing_tests("3 passed in 0.2s") == []


def test_newly_failing_tests_are_a_regression_carried_by_the_patch() -> None:
    before = run(
        "failed",
        1,
        "FAILED tests/rules/test_old.py::test_was_red - AssertionError\n",
    )
    after = run(
        "failed",
        1,
        "FAILED tests/rules/test_old.py::test_was_red - AssertionError\n"
        "FAILED tests/rules/test_new.py::test_broke - AssertionError\n",
    )
    report = regression_report(before, after)
    assert report["classification"] == "regression"
    assert report["regression"] is True
    assert report["newly_failing"] == ["tests/rules/test_new.py::test_broke"]
    assert report["still_failing"] == ["tests/rules/test_old.py::test_was_red"]


def test_the_same_failures_on_the_base_are_inherited() -> None:
    before = run(
        "failed",
        1,
        "FAILED tests/rules/test_old.py::test_was_red - AssertionError\n",
    )
    after = run(
        "failed",
        1,
        "FAILED tests/rules/test_old.py::test_was_red - AssertionError\n",
    )
    report = regression_report(before, after)
    assert report["classification"] == "inherited"
    assert report["regression"] is False
    assert report["newly_failing"] == []


def test_a_green_base_and_a_red_patch_is_always_a_regression() -> None:
    # Even without parseable test ids the statuses decide.
    report = regression_report(run("passed", 0), run("failed", 1, "2 failed"))
    assert report["classification"] == "regression"
    assert report["regression"] is True


def test_a_red_base_that_turns_green_is_an_improvement() -> None:
    before = run("failed", 1, "FAILED tests/rules/test_old.py::test_was_red\n")
    report = regression_report(before, run("passed", 0))
    assert report["classification"] == "improved"
    assert report["regression"] is False
    assert report["newly_passing"] == ["tests/rules/test_old.py::test_was_red"]


def test_without_a_baseline_the_attribution_is_unavailable_never_a_pass() -> None:
    report = regression_report(None, run("failed", 1, "2 failed"))
    assert report["classification"] == "unavailable"
    assert report["regression"] is None
    assert report["reason"] == "no baseline run on the base"
    # And an unattributable after run cannot be explained either.
    report = regression_report(run("passed", 0), None)
    assert report["classification"] == "unavailable"
    assert report["reason"] == "the after run is not attributable"


def test_unparseable_failures_on_both_sides_stay_unattributed() -> None:
    before = run("timed_out", None)
    after = run("failed", 1, "no ids in here")
    report = regression_report(before, after)
    assert report["classification"] == "unavailable"
    assert report["regression"] is None
    assert report["reason"]
