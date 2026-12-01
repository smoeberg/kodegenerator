"""Tests for the pipeline integration + gate approval flow (Opgave 3 & 4)."""

from __future__ import annotations

import pytest

from execution.pipeline_executors import build_pipeline_executor_registry
from runtime.pipeline_orchestrator import PipelineOrchestrator
from runtime.pipeline_state_store import PipelineStateStore
from services.task_execution_service import DictTaskExecutorFactory
from tests.kravspec_fixtures import ready_yaml


class _FakeRuntime:
    """Duck-type of DORRuntime core signature used by the orchestrator."""

    def __init__(self) -> None:
        self.workflows: dict = {}

    def get_workflow(self, context, workflow_id):
        return self.workflows.get(workflow_id)

    def create_workflow(self, context, name, description=""):
        return None

    def transition_workflow(self, context, workflow_id, new_state, evidence=None):
        wf = self.workflows.get(workflow_id)
        if wf is not None:
            wf.current_state = new_state
        return wf


YAML_SPEC = ready_yaml("""
project_name: Demo
project_description: A demo pipeline
requirements:
  - id: R1
    description: User can log in
    acceptance_criteria: ["GET /health returns 200"]
""")


@pytest.fixture()
def orch():
    return PipelineOrchestrator(_FakeRuntime())


def test_pipeline_executor_registry_covers_all_states(orch):
    registry = build_pipeline_executor_registry()
    for task_type in [
        "generate_architecture",
        "generate_contracts",
        "generate_code",
        "generate_tests",
        "run_tests",
        "deploy",
        "release",
    ]:
        assert task_type in registry, f"missing executor: {task_type}"
    architecture = registry["generate_architecture"].execute(
        {"name": "demo", "requirements": YAML_SPEC}
    )
    contracts = registry["generate_contracts"].execute(
        {**architecture, "requirements": YAML_SPEC}
    )
    assert contracts["status"] == "success"


def test_pipeline_starts_and_blocks_at_requirements_gate(orch):
    wid = orch.start_pipeline(YAML_SPEC, "org-1", "creator-1")
    assert wid
    wf = orch._workflows[wid]
    assert wf.current_state.value == "requirements_validated"

    orch.advance_pipeline(wid)
    # Gate remains pending: no advance past the requirements gate.
    assert wf.current_state.value == "requirements_validated"


def test_gate_approval_advances_pipeline(orch):
    wid = orch.start_pipeline(YAML_SPEC, "org-1", "creator-1")
    wf = orch._workflows[wid]

    # Find the requirements gate
    gate = next(g for g in wf.gates if "requirements" in g.name.lower())
    assert gate.decision_id is None

    approved = orch.approve_gate(wid, gate.id, "approver-1")
    assert approved
    assert gate.decision_id is not None
    # Pipeline should now advance to the first task state.
    orch.advance_pipeline(wid)
    assert wf.current_state != "requirements_validated"


def test_task_completion_advances_to_next_state(orch):
    wid = orch.start_pipeline(YAML_SPEC, "org-1", "creator-1")
    wf = orch._workflows[wid]

    gate = next(g for g in wf.gates if "requirements" in g.name.lower())
    orch.approve_gate(wid, gate.id, "approver-1")
    orch.advance_pipeline(wid)

    tasks = orch.list_tasks(wid)
    assert tasks, "expected a task to be created after gate approval"

    # Complete the architecture task
    task = tasks[0]
    task.result = {"architecture": {"name": "demo"}}
    orch.handle_task_completion(task)

    assert wf.current_state.value == "architecture_generated"


def test_canonical_factory_dispatches_pipeline_tasks():
    factory = DictTaskExecutorFactory(executors=build_pipeline_executor_registry())
    result = factory.get("generate_architecture").execute(
        {"name": "demo", "requirements": YAML_SPEC}
    )
    assert result["status"] == "success"
    with pytest.raises(LookupError):
        factory.get("unknown_type")


def test_pipeline_state_survives_orchestrator_restart(tmp_path):
    store = PipelineStateStore(tmp_path / "pipeline.json")
    first = PipelineOrchestrator(_FakeRuntime(), state_store=store)
    wid = first.start_pipeline(YAML_SPEC, "org-1", "creator-1")
    gate = next(
        g for g in first._workflows[wid].gates if "requirements" in g.name.lower()
    )
    first.approve_gate(wid, gate.id, "approver-1")
    assert first.list_tasks(wid)

    restored = PipelineOrchestrator(_FakeRuntime(), state_store=store)
    assert restored.get_pipeline_status(wid)["state_name"] == "architecture_generating"
    assert len(restored.list_tasks(wid)) == 1
    restored_gate = next(g for g in restored._workflows[wid].gates if g.id == gate.id)
    assert restored_gate.decision_id == gate.decision_id


def test_a_pipeline_on_an_approved_baseline_carries_the_boards_approval(orch) -> None:
    """Decision 49: the baseline approval is the requirements gate's; asked once."""
    import yaml as _yaml

    from domain.requirements_provenance import requirements_fingerprint

    spec = _yaml.safe_load(YAML_SPEC)
    baseline = {
        "version": 3,
        "fingerprint": requirements_fingerprint(spec),
        "decided_by": "alice",
        "decided_at": "2026-12-01T09:00:00+00:00",
    }
    wid = orch.start_pipeline(YAML_SPEC, "org-1", "bob", project_id="p1", project_key="p1", baseline=baseline)
    workflow = orch._workflows[wid]
    approval = workflow.context["gate_approvals"][-1]
    assert approval["gate_id"] == "gate_requirements_approval" and approval["approver"] == "alice"
    assert approval["baseline_version"] == 3
    assert approval["requirements_fingerprint"] == baseline["fingerprint"]
    assert orch.get_gate_decision(wid, "gate_requirements_approval") == "approved"
    orch.advance_pipeline(wid)
    assert getattr(workflow.current_state, "value", workflow.current_state) != "requirements_validated"

    with pytest.raises(ValueError, match="not the approved baseline"):
        orch.start_pipeline(YAML_SPEC, "org-1", "bob", baseline={**baseline, "fingerprint": "0" * 64})
