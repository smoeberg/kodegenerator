"""Hard budget stop: a provably spent declared budget refuses the next retry.

Scope note (candidate A follow-up to #412): the stop lives in
``record_job_failed`` — the only place a new attempt is opened — and only
fires when the spend is *known* and at or above the declared budget. Unknown
spend never proves exhaustion (the derived alerts flag it), and an
undeclared budget never stops a task. Attempt 1 is never blocked.
"""

from __future__ import annotations

from domain.agent_job import AgentJobRecord, AgentJobStatus
from domain.task_budget import (
    budget_exhausted,
    normalize_usage,
    resolve_task_budget,
    sum_task_usage,
)
from domain.task import TaskStatus

from tests.pipeline.test_dod_gate import _to_architecture_task
from tests.pipeline.test_requirements_provenance_and_jobs import _orchestrator, _MemoryStore
from services.swarm_task_queue import SwarmTaskQueue
from runtime.pipeline_registry import PipelineAwareQueue


def _job(
    job_id: str,
    task_id: str,
    status: AgentJobStatus,
    usage: dict | None = None,
    started: bool = False,
) -> AgentJobRecord:
    job = AgentJobRecord(
        job_id=job_id,
        organization_id="org-1",
        workflow_id="wf-1",
        task_id=task_id,
        task_type="generate_architecture",
        role="architect",
        attempt=1,
        requirements=None,
    )
    if started:
        job = job.start("worker-1")
    if status in (AgentJobStatus.FAILED, AgentJobStatus.SUCCEEDED):
        job = job.close(status, usage=usage)
    return job


def test_normalize_usage_keeps_only_canonical_numeric_keys() -> None:
    normalized = normalize_usage({
        "input_tokens": 600,
        "output_tokens": 500,
        "cost_usd": 0.25,
        "prompt_tokens": 700,
        "session_id": "abc",
        "nested": {"tokens": 1},
        "input_tokens_str": "600",
    })
    assert normalized == {
        "input_tokens": 600,
        "output_tokens": 500,
        "cost_usd": 0.25,
        "prompt_tokens": 700,
    }
    # Booleans are never numeric spend; unknown spend stays None, never 0.
    assert normalize_usage({"input_tokens": True}) is None
    assert normalize_usage({}) is None
    assert normalize_usage(None) is None
    assert normalize_usage("600 tokens") is None


def test_the_queue_facade_forwards_the_failed_attempts_spend() -> None:
    raw_queue = SwarmTaskQueue(lease_seconds=60)
    store = _MemoryStore()
    orch = _orchestrator(task_queue=raw_queue, state_store=store)
    wid, _, task = _to_architecture_task(orch)
    task.metadata["max_total_tokens"] = 1000
    queue = PipelineAwareQueue(raw_queue, orch)

    claimed = queue.claim_next_task("worker-1", [])
    assert claimed.task_id == task.id

    queue.fail_task(
        task.id,
        "worker-1",
        "boom",
        retry=True,
        usage={"input_tokens": 600, "output_tokens": 500},
    )

    jobs = orch.list_job_records(wid)
    assert len(jobs) == 1  # the spend was forwarded and the stop refused retry
    assert jobs[0].status == AgentJobStatus.FAILED
    assert jobs[0].usage["input_tokens"] == 600
    assert task.metadata["budget_exhausted"]["spent_total_tokens"] == 1100


def test_resolve_task_budget_prefers_task_then_default_then_undeclared(
    monkeypatch,
) -> None:
    declared = resolve_task_budget({"max_total_tokens": 4000})
    assert declared.budget_total_tokens == 4000
    assert declared.source == "task"
    monkeypatch.setenv("DOR_TASK_BUDGET_TOKENS", "1500")
    default = resolve_task_budget({})
    assert (default.budget_total_tokens, default.source) == (
        1500,
        "organization_default",
    )
    monkeypatch.delenv("DOR_TASK_BUDGET_TOKENS")
    assert resolve_task_budget({}).source == "undeclared"
    assert resolve_task_budget({}).budget_total_tokens is None


def test_sum_task_usage_skips_queued_and_flags_unknown_spend() -> None:
    finished = _job("j-1", "t-1", AgentJobStatus.SUCCEEDED, {
        "input_tokens": 100, "output_tokens": 50,
    }, started=True)
    queued = _job("j-2", "t-1", AgentJobStatus.QUEUED)

    usage = sum_task_usage([finished, queued])

    assert usage.spent_total_tokens == 150
    assert usage.complete is True

    started_no_usage = _job("j-3", "t-1", AgentJobStatus.FAILED, None, started=True)
    incomplete = sum_task_usage([finished, started_no_usage])
    assert incomplete.spent_total_tokens is None
    assert incomplete.complete is False


def test_budget_exhausted_requires_declaration_and_known_spend() -> None:
    from domain.task_budget import TaskBudget, TaskUsage

    declared = TaskBudget(1000, "task")
    assert budget_exhausted(declared, TaskUsage(1000, None, None, True)) is True
    assert budget_exhausted(declared, TaskUsage(1100, None, None, True)) is True
    assert budget_exhausted(declared, TaskUsage(999, None, None, True)) is False
    # Unknown spend never proves exhaustion; undeclared never stops.
    assert budget_exhausted(declared, TaskUsage(None, None, None, False)) is False
    assert budget_exhausted(
        TaskBudget(None, "undeclared"), TaskUsage(5000, None, None, True)
    ) is False


def test_an_exhausted_budget_refuses_the_retry() -> None:
    orch = _orchestrator()
    wid, workflow, task = _to_architecture_task(orch)
    task.metadata["max_total_tokens"] = 1000
    orch.record_job_started(task.id, "worker-1")

    orch.record_job_failed(
        task.id,
        "boom",
        retrying=True,
        usage={"input_tokens": 600, "output_tokens": 500},
    )

    jobs = orch.list_job_records(wid)
    assert len(jobs) == 1  # no attempt 2 was opened
    assert jobs[0].status == AgentJobStatus.FAILED
    assert jobs[0].usage["input_tokens"] == 600
    assert task.metadata["budget_exhausted"] == {
        "budget_total_tokens": 1000,
        "spent_total_tokens": 1100,
        "stopped_after_attempt": 1,
    }
    assert task.last_error == "budget_exhausted: 1100/1000 tokens"
    assert task.status == TaskStatus.FAILED


def test_a_retry_is_allowed_while_the_budget_last() -> None:
    orch = _orchestrator()
    wid, _, task = _to_architecture_task(orch)
    task.metadata["max_total_tokens"] = 1000
    orch.record_job_started(task.id, "worker-1")

    orch.record_job_failed(
        task.id,
        "boom",
        retrying=True,
        usage={"input_tokens": 300, "output_tokens": 300},
    )

    jobs = orch.list_job_records(wid)
    assert len(jobs) == 2
    assert jobs[0].status == AgentJobStatus.FAILED
    assert jobs[1].status == AgentJobStatus.QUEUED
    assert jobs[1].attempt == 2
    assert "budget_exhausted" not in task.metadata


def test_unknown_spend_and_undeclared_budgets_never_stop() -> None:
    orch = _orchestrator()
    wid_unknown, _, task_unknown = _to_architecture_task(orch)
    task_unknown.metadata["max_total_tokens"] = 1000
    orch.record_job_started(task_unknown.id, "worker-1")
    # Failed attempt without reported usage: spend is unknown, never a stop.
    orch.record_job_failed(task_unknown.id, "boom", retrying=True)
    assert len(orch.list_job_records(wid_unknown)) == 2
    assert "budget_exhausted" not in task_unknown.metadata

    orch_unknown_count = len(orch.list_job_records(wid_unknown))
    assert orch_unknown_count == 2

    wid_free, _, task_free = _to_architecture_task(orch)
    orch.record_job_started(task_free.id, "worker-1")
    orch.record_job_failed(
        task_free.id,
        "boom",
        retrying=True,
        usage={"input_tokens": 10_000, "output_tokens": 10_000},
    )
    assert len(orch.list_job_records(wid_free)) == 2
    assert "budget_exhausted" not in task_free.metadata
