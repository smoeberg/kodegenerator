"""Systematic failure classification for bot executions (D1, GAP-39).

One failure, three origins: ``environment`` (the runtime failed, not the
work), ``code`` (the delivery's own tests rejected it) and ``agent`` (the
bot failed to produce a delivery). The classifier is a pure read-model over
recorded signals — it never guesses: when the signals do not identify an
origin the result is ``unknown``, never a fabricated verdict.

The rules follow the A0 method (``docs/TEST_ENV_DIFF.md``): suspect the
environment first, and only blame code when the project's own tests ran to
completion and failed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Mapping

#: Exit codes that mean the command never ran: 126 not executable,
#: 127 command not found.
TOOL_MISSING_EXIT_CODES = frozenset({126, 127})

#: Detail fragments that evidence a broken runtime rather than bad work.
ENVIRONMENT_DETAIL_MARKERS = (
    "command not found",
    "no such file or directory",
    "permission denied",
    "connection",
    "timed out",
    "timeout",
    "authentication",
    "could not resolve",
    "oserror",
    "not a git repository",
)


class FailureOrigin(Enum):
    """Where a failed execution step went wrong."""

    ENVIRONMENT = auto()
    CODE = auto()
    AGENT = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class FailureClassification:
    """One classified failure with its evidence."""

    origin: FailureOrigin
    evidence: str

    def as_dict(self) -> dict[str, str]:
        return {"origin": self.origin.name.lower(), "evidence": self.evidence}


def classify_failure(
    *,
    step: str,
    status: str | None = None,
    exit_code: int | None = None,
    detail: str = "",
) -> FailureClassification:
    """Classify one failed execution ``step`` from its recorded signals."""
    detail_text = str(detail or "").lower()

    if step == "tests":
        if status == "failed":
            if exit_code in TOOL_MISSING_EXIT_CODES or _matches(detail_text):
                return _environment(step, detail_text or f"exit {exit_code}")
            return FailureClassification(
                FailureOrigin.CODE, f"tests failed (exit {exit_code})"
            )
        if status == "timed_out":
            return _environment(step, detail_text or "timed out")
        if status == "error":
            return _environment(step, detail_text)
        return FailureClassification(
            FailureOrigin.UNKNOWN, str(detail or status or "no failure recorded")
        )

    if step == "coder":
        if exit_code not in (None, 0):
            return FailureClassification(
                FailureOrigin.AGENT, f"coder exited {exit_code}"
            )
        if status == "failed":
            return FailureClassification(
                FailureOrigin.AGENT, str(detail or "coder failed")
            )
        return FailureClassification(
            FailureOrigin.UNKNOWN, str(detail or status or "no failure recorded")
        )

    if step in ("workspace", "git", "forgejo", "network", "runtime"):
        return _environment(step, detail_text)

    if _matches(detail_text):
        return _environment(step, detail_text)
    return FailureClassification(
        FailureOrigin.UNKNOWN, str(detail or "no failure recorded")
    )


def classify_test_failure(tests: Mapping[str, Any]) -> FailureClassification:
    """Classify a failed test-gate result dict (``_gate_on_tests`` shape)."""
    return classify_failure(
        step="tests",
        status=tests.get("status"),
        exit_code=tests.get("exit_code"),
        detail=str(tests.get("reason") or ""),
    )


def _environment(step: str, detail: str) -> FailureClassification:
    evidence = detail or f"{step} failed"
    return FailureClassification(FailureOrigin.ENVIRONMENT, evidence)


def _matches(detail_text: str) -> bool:
    return any(marker in detail_text for marker in ENVIRONMENT_DETAIL_MARKERS)


__all__ = [
    "FailureClassification",
    "FailureOrigin",
    "classify_failure",
    "classify_test_failure",
]
