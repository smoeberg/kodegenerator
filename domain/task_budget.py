"""Task budget core shared by the orchestrator and the read projections.

The hard budget stop (scope note, candidate A follow-up to #412) and the
derived budget projections must never drift apart, so budget resolution and
usage summation live here once and both sides import them.

Fail-closed honesty: undeclared budgets are never invented, queued attempts
have not run (their absent usage is not unknown data), and a started attempt
without recorded usage makes the spent sum unknown — flagged, never guessed.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from domain.agent_job import AgentJobRecord, AgentJobStatus

#: Organization-wide default when a task declares no budget of its own.
TASK_BUDGET_TOKENS_ENV = "DOR_TASK_BUDGET_TOKENS"

WARNING_UTILISATION = 0.8
CRITICAL_UTILISATION = 1.0


@dataclass(frozen=True)
class TaskBudget:
    budget_total_tokens: int | None
    source: str  # "task" | "organization_default" | "undeclared"

    @property
    def declared(self) -> bool:
        return self.budget_total_tokens is not None


@dataclass(frozen=True)
class TaskUsage:
    """Summed recorded usage across a task's attempts.

    ``complete`` is False when at least one started attempt has no recorded
    usage; the sums are then a lower bound and consumers must treat the
    spend as unknown, never green.
    """

    spent_total_tokens: int | None
    spent_duration_seconds: float | None
    spent_cost_usd: float | None
    complete: bool


def resolve_task_budget(metadata: Mapping[str, Any] | None) -> TaskBudget:
    """Task-declared budget, else the organization default, else undeclared."""
    raw = (metadata or {}).get("max_total_tokens")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return TaskBudget(int(raw), "task")
    env = os.environ.get(TASK_BUDGET_TOKENS_ENV)
    if not env:
        return TaskBudget(None, "undeclared")
    try:
        default = int(env)
    except ValueError:
        return TaskBudget(None, "undeclared")
    if default > 0:
        return TaskBudget(default, "organization_default")
    return TaskBudget(None, "undeclared")


def sum_task_usage(jobs: list[AgentJobRecord]) -> TaskUsage:
    """Sum one task's recorded usage across attempts; never guess the rest."""
    spent_tokens: int | None = 0
    spent_seconds: float | None = 0.0
    spent_cost: float | None = None
    complete = True
    for job in jobs:
        if job.status == AgentJobStatus.QUEUED:
            continue
        usage = dict(job.usage or {})
        inp = usage.get("input_tokens", usage.get("prompt_tokens"))
        out = usage.get("output_tokens", usage.get("completion_tokens"))
        if isinstance(inp, (int, float)) and isinstance(out, (int, float)):
            if spent_tokens is not None:
                spent_tokens += int(inp) + int(out)
        else:
            spent_tokens = None
            complete = False
        duration = job.duration_seconds
        if duration is not None:
            if spent_seconds is not None:
                spent_seconds += duration
        else:
            spent_seconds = None
            complete = False
        cost = usage.get("cost_usd")
        if isinstance(cost, (int, float)):
            spent_cost = (spent_cost or 0.0) + float(cost)
    return TaskUsage(spent_tokens, spent_seconds, spent_cost, complete)


def normalize_usage(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Project a worker-reported usage mapping onto the kernel's keys.

    A failed attempt's spend is accepted as reported by the authenticated
    worker at write time — never derived afterwards. Keys the kernel does
    not read are dropped, non-numeric values are dropped, and a mapping
    with none of the canonical keys left is ``None``: unknown spend stays
    unknown, never green.
    """
    if not isinstance(usage, Mapping):
        return None
    normalized: dict[str, Any] = {}
    for key in (
        "input_tokens",
        "prompt_tokens",
        "output_tokens",
        "completion_tokens",
        "cost_usd",
    ):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            normalized[key] = value
    return normalized or None


def budget_exhausted(budget: TaskBudget, usage: TaskUsage) -> bool:
    """True only when a declared budget is provably spent.

    Unknown spend never proves exhaustion (it is flagged as a warning by the
    derived alerts instead), and an undeclared budget never stops a task.
    """
    if not budget.declared or usage.spent_total_tokens is None:
        return False
    return usage.spent_total_tokens >= budget.budget_total_tokens  # type: ignore[operator]
