"""Before/after regression comparison for a delivery's test gate (D3, GAP-21).

Until now a failing gate only said that the tests failed after the
patch. It could not tell whether the patch broke tests that passed on
the base or inherited failures that were already there. The comparison
runs the same discovered suite on the untouched base and attributes the
failure: newly failing tests are a regression carried by the patch, the
same failures on both sides are inherited, and without a comparable
baseline the attribution is ``unavailable`` — which is never a pass.
The gate itself stays fail-closed either way; this report explains the
failure it already rejects.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

#: Failing test ids in a pytest short summary: ``FAILED path::test - msg``.
_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$", re.MULTILINE)
#: Failing test ids in a unittest traceback: ``FAIL: name (module.Class)``.
_UNITTEST = re.compile(r"^(?:FAIL|ERROR): (\S+)(?: \(([^)]+)\))?", re.MULTILINE)

#: Run statuses that cannot be attributed test by test.
_UNATTRIBUTABLE = ("not_run", "error", None)


def failing_tests(output: str) -> list[str]:
    """The failing test ids visible in a test run's output tail."""
    text = output or ""
    ids = set(_PYTEST.findall(text))
    for name, cls in _UNITTEST.findall(text):
        ids.add(f"{cls}.{name}" if cls else name)
    return sorted(ids)


def _attributable_ids(run: Mapping[str, Any] | None) -> list[str]:
    """The failing ids for one run: structured first, output tail as fallback.

    A pytest run carries its complete failing-id list in
    ``failed_tests`` (from the JUnit XML report), so a truncated output
    tail can never silently drop failures from the attribution. Only
    when no structured list exists — an older run record or a command
    that cannot produce one — is the tail parsed.
    """
    structured = (run or {}).get("failed_tests")
    if structured is not None:
        return sorted(structured)
    return failing_tests((run or {}).get("output_tail") or "")


def regression_report(
    before: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Compare the same suite before and after the patch (GAP-21).

    ``before`` and ``after`` are test-run dicts in the
    ``services.test_runner`` shape (``None`` when the run did not
    happen). The classification: ``regression`` when the patch carries
    newly failing tests, ``inherited`` when the base already failed the
    same tests, ``improved``/``passing`` for a green after-run and
    ``unavailable`` — with a reason — whenever the two runs cannot be
    attributed.
    """
    before_failing = _attributable_ids(before)
    after_failing = _attributable_ids(after)
    before_status = (before or {}).get("status")
    after_status = (after or {}).get("status")
    report: dict[str, Any] = {
        "strategy": "same_tests_before_and_after",
        "before": None
        if before is None
        else {"status": before_status, "failing": before_failing},
        "after": None
        if after is None
        else {"status": after_status, "failing": after_failing},
        "newly_failing": [],
        "newly_passing": [],
        "still_failing": [],
        "regression": None,
        "classification": "unavailable",
        "reason": None,
    }
    if after is None or after_status in _UNATTRIBUTABLE:
        report["reason"] = "the after run is not attributable"
        return report
    if before is None or before_status in _UNATTRIBUTABLE:
        report["reason"] = "no baseline run on the base"
        return report
    base_ids = set(before_failing)
    newly = [t for t in after_failing if t not in base_ids]
    passing = [t for t in before_failing if t not in set(after_failing)]
    still = [t for t in after_failing if t in base_ids]
    report.update(
        newly_failing=newly,
        newly_passing=passing,
        still_failing=still,
    )
    if after_status == "passed":
        report.update(
            regression=False,
            classification="improved" if before_status != "passed" else "passing",
        )
        return report
    if before_status == "passed":
        # A green base and a red patch: a regression, with or without ids.
        report.update(regression=True, classification="regression")
        return report
    if newly:
        report.update(regression=True, classification="regression")
    elif (
        before_status == "failed"
        and after_status == "failed"
        and before_failing
        and after_failing
    ):
        report.update(regression=False, classification="inherited")
    else:
        report["reason"] = (
            "the failure could not be attributed from the two run outputs"
        )
    return report
