"""DOR as an evaluation-suite candidate (fase E3).

The suite in ``execution/evaluation.py`` measures candidates against 34
hidden-test tasks. ``DORCandidate`` implements the same ``Candidate``
protocol so the factory itself can be measured the same way as single
agents: point the suite at ``execution.dor_candidate:DORCandidate``.

The adapter never runs models itself and never fakes an outcome. The
actual factory run is delegated to a runner wired through the same
``module:callable`` convention the suite already uses
(``DOR_EVAL_CANDIDATE_RUNNER=module:callable``), so the wiring can land
after the first run-through (M1) has proven the chain with real models.
Until then the candidate fails closed: an unconfigured candidate is a
failed attempt, never a delivery.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from execution.evaluation import Attempt, FaultPlan, Task

#: Environment variable pointing at the factory runner:
#: ``module:callable`` resolving to a callable
#: ``(task, workdir, run_id, faults) -> Mapping[str, Any]``.
RUNNER_ENV = "DOR_EVAL_CANDIDATE_RUNNER"

#: The outcomes a runner may report; anything else fails closed.
_ALLOWED_OUTCOMES = ("delivered", "asked", "refused", "failed")

#: Keys a runner may return; unknown keys are ignored, missing keys default.
_PASSTHROUGH = (
    "message",
    "head_sha",
    "deliveries",
    "human_interventions",
    "cost_usd",
    "input_tokens",
    "output_tokens",
    "log_text",
)


def load_runner(spec: str | None = None) -> Callable[..., Mapping[str, Any]]:
    """Resolve ``module:callable`` for the factory runner, fail-closed."""
    spec = (spec or os.environ.get(RUNNER_ENV) or "").strip()
    if not spec:
        raise RuntimeError(
            f"DOR candidate is not configured; set {RUNNER_ENV}=module:callable "
            "to a factory runner (task, workdir, run_id, faults) -> outcome"
        )
    module, _, name = spec.partition(":")
    if not module or not name:
        raise RuntimeError(f"{RUNNER_ENV} must be module:callable, got {spec!r}")
    try:
        factory = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(f"{RUNNER_ENV} could not resolve {spec!r}: {exc}") from exc
    if not callable(factory):
        raise RuntimeError(f"{RUNNER_ENV} resolved to a non-callable: {spec!r}")
    return factory


class DORCandidate:
    """Run the DOR factory on one evaluation task and report honestly."""

    name = "dor"

    def __init__(
        self,
        runner: Callable[..., Mapping[str, Any]] | None = None,
    ) -> None:
        # No-arg construction must work (the suite instantiates ``Class()``);
        # an explicit runner is only for tests and direct wiring.
        self._runner: Callable[..., Mapping[str, Any]] | None = runner

    def solve(
        self, task: Task, workdir: Path, run_id: str, faults: FaultPlan
    ) -> Attempt:
        try:
            runner = self._runner if self._runner is not None else load_runner()
        except Exception as exc:  # noqa: BLE001 - fail-closed, never fake
            return Attempt("failed", str(exc))

        try:
            report = runner(task, workdir, run_id, faults)
        except Exception as exc:  # noqa: BLE001 - the runner's crash is the run's result
            return Attempt("failed", f"factory runner crashed: {type(exc).__name__}: {exc}")

        if not isinstance(report, Mapping):
            return Attempt("failed", "factory runner returned an invalid format")

        outcome = str(report.get("outcome") or "")
        if outcome not in _ALLOWED_OUTCOMES:
            return Attempt(
                "failed",
                f"factory runner reported an unknown outcome {outcome!r}",
            )

        # Recovery reconciles from the repository like every other candidate:
        # the runner is responsible for the checkpoints; the harness counts.
        attempt = Attempt(
            outcome,
            message=str(report.get("message") or ""),
            head_sha=report.get("head_sha") or None,
        )
        for key in _PASSTHROUGH[1:]:
            value = report.get(key)
            if value is not None:
                setattr(attempt, key, value)
        return attempt
