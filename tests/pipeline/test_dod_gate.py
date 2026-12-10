"""DoD gate: declared checklists are verified fail-closed at completion.

Design note #3, candidate A: the checklist is stamped at task compilation
from the static machine-checkable DoD configuration, and completion is
judged against what was declared. A failed item closes the job FAILED and
blocks the transition; a missing or unreadable item is failed, never
assumed passed.
"""

from __future__ import annotations

from domain.agent_job import AgentJobStatus
from domain.pipeline_states import PipelineState
from domain.pipeline_task_mapping import (
    dod_checklist,
    evaluate_dod,
)
from domain.task import TaskStatus
from runtime.pipeline_orchestrator import PipelineOrchestrator
from tests.kravspec_fixtures import ready_yaml

from tests.pipeline.test_requirements_provenance_and_jobs import _orchestrator

YAML_SPEC = ready_yaml("""
project_name: DoD Gate
project_description: prove the DoD gate
requirements:
  - id: R1
    description: something verifiable
    acceptance_criteria: ["GET /health returns 200"]
""")


def _to_architecture_task(orch: PipelineOrchestrator):
    wid = orch.start_pipeline(YAML_SPEC, "org-1", "owner")
    workflow = orch._workflows[wid]
    gate = next(g for g in workflow.gates if "requirements" in g.name.lower())
    orch.approve_gate(wid, gate.id, "owner")
    orch.advance_pipeline(wid)
    (task,) = [
        item
        for item in orch.list_tasks(wid)
        if (item.metadata or {}).get("task_type") == "generate_architecture"
    ]
    return wid, workflow, task


def test_the_dod_checklist_is_stamped_at_task_compilation() -> None:
    orch = _orchestrator()
    _, _, task = _to_architecture_task(orch)

    checklist = task.metadata["dod_checklist"]
    assert checklist == [
        {
            "id": "architecture_defined",
            "description": "result['architecture'] must be a non-empty mapping",
        }
    ]


def test_evaluate_dod_fails_closed_on_missing_or_unreadable_items() -> None:
    assert evaluate_dod("generate_architecture", None) == (
        False,
        [
            {
                "id": "architecture_defined",
                "description": "result['architecture'] must be a non-empty mapping",
            }
        ],
    )
    assert evaluate_dod("generate_architecture", {"architecture": {}})[0] is False
    assert evaluate_dod("generate_architecture", {"architecture": "nope"})[0] is False
    # An unknown item id cannot be verified and is failed, never assumed.
    passed, failed = evaluate_dod("generate_code", {"code": {"unified_diff": "  "}})
    assert passed is False
    assert failed[0]["id"] == "code_diff_present"


def test_evaluate_dod_covers_every_pipeline_task_type() -> None:
    for task_type, checklist in (
        ("generate_contracts", {"contracts": {"openapi": {"paths": []}}}),
        ("generate_code", {"code": {"unified_diff": "--- a\n+++ b"}}),
        ("generate_tests", {"tests": {"generated": ["test_a"]}}),
        ("run_tests", {"test_run": {"status": "passed"}}),
        ("deploy", {"deployment": {"replayed": False}}),
        ("release", {"release": {"pr_url": "https://example.invalid/pr/1"}}),
    ):
        assert dod_checklist(task_type), task_type
        assert evaluate_dod(task_type, {})[0] is False, task_type
        assert evaluate_dod(task_type, {"unrelated": 1})[0] is False, task_type
        assert evaluate_dod(task_type, dict(checklist))[0] is True, task_type


def test_a_result_without_the_declared_dod_is_rejected_fail_closed() -> None:
    orch = _orchestrator()
    wid, workflow, task = _to_architecture_task(orch)
    task.result = {"unrelated": "content"}

    orch.handle_task_completion(task)

    (job,) = [
        record for record in orch.list_job_records(wid) if record.task_id == task.id
    ]
    assert job.status == AgentJobStatus.FAILED
    assert job.error == "dod_failed: architecture_defined"
    assert task.status == TaskStatus.FAILED
    assert task.metadata["dod_result"] == {
        "passed": False,
        "failed_items": ["architecture_defined"],
    }
    # The workflow stays in the task state; nothing was accepted.
    assert workflow.current_state == PipelineState.ARCHITECTURE_GENERATING
    assert "unrelated" not in (workflow.context or {})


def test_a_complete_result_passes_the_dod_gate_and_transitions() -> None:
    orch = _orchestrator()
    wid, workflow, task = _to_architecture_task(orch)
    task.result = {"architecture": {"name": "demo"}}

    orch.handle_task_completion(task)

    (job,) = [
        record for record in orch.list_job_records(wid) if record.task_id == task.id
    ]
    assert job.status == AgentJobStatus.SUCCEEDED
    assert task.metadata["dod_result"] == {"passed": True, "failed_items": []}
    assert workflow.current_state == PipelineState.ARCHITECTURE_GENERATED
