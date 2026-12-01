"""The councils in a change run (decision 49): revise what changed, keep the rest."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from execution import change_mode
from tests.execution.test_architecture_council import council, proposal, review

OLD_REQUIREMENTS = {
    "requirements": [
        {"id": "REG-01", "description": "Regler"},
        {"id": "REG-02", "description": "Versioner"},
        {"id": "REG-03", "description": "Målinger"},
    ]
}


def change(**diff):
    return {
        "from_workflow": "wf-1",
        "diff": {"added": [], "changed": [], "removed": [], **diff},
        "previous_requirement_ids": ["REG-01", "REG-02", "REG-03"],
        "previous_architecture": proposal(),
        "previous_contracts": {
            "acceptance_criteria": [
                {"id": "AC-REG-01-1", "requirement_id": "REG-01"},
                {"id": "AC-REG-03-1", "requirement_id": "REG-03"},
            ]
        },
        "previous_work_plan": {
            "packages": [
                {"logical_task_id": "contract-foundation", "task_type": "contract_foundation", "requirement_ids": ["REG-01"]},
                {"logical_task_id": "module-rules", "requirement_ids": ["REG-01", "REG-02"]},
                {"logical_task_id": "module-metrics", "requirement_ids": ["REG-03"]},
            ]
        },
    }


def test_what_the_change_does_not_touch_must_keep_its_id() -> None:
    c = change(changed=["REG-03"])
    assert change_mode.untouched(c) == {"REG-01", "REG-02"}
    # The architecture: "rules" (REG-01, REG-02) must stay; "metrics" may change.
    renamed = proposal()
    renamed["modules"][0]["id"] = "rule-store"
    assert [f["target"] for f in change_mode.kept_modules(renamed, c)] == ["rules"]
    assert change_mode.kept_modules(proposal(), c) == []
    # The contracts: REG-01's criterion stays; REG-03's may go.
    assert [f["target"] for f in change_mode.kept_criteria({"acceptance_criteria": []}, c)] == ["AC-REG-01-1"]
    # The work packages: module-rules stays; the foundation is rebuilt anyway.
    found = change_mode.kept_packages({"packages": [{"package_id": "module-metrics-v2"}]}, c)
    assert [f["target"] for f in found] == ["module-rules"]
    assert found[0]["code"] == "package_not_kept"


def test_without_an_approved_change_prompt_the_council_works_as_the_first_time() -> None:
    prompt, recorded = change_mode.mode("architecture", change(changed=["REG-03"]))
    assert prompt is None and recorded["used"] is False
    assert "architect/revise_architecture is not approved" in recorded["reason"]
    assert change_mode.mode("architecture", None) == (None, None)

    c, architect, _ = council([proposal()], [review("approve")])
    outcome = c.run(
        {**OLD_REQUIREMENTS, "project_name": "x"},
        organization_id="org-1",
        actor_id="owner",
        run_key="t",
        change=change(changed=["REG-03"]),
    )
    assert outcome["change_mode"]["used"] is False
    assert "previous_architecture" not in architect.prompts[0]


def test_with_an_approved_change_prompt_the_architect_revises_and_must_keep_ids(monkeypatch) -> None:
    fake = SimpleNamespace(text="Revise only what the change requires.", ref="architect/revise_architecture@v1+abc")
    monkeypatch.setattr(change_mode, "change_prompt", lambda council: fake)
    renamed = proposal()
    renamed["modules"][0]["id"] = "rule-store"
    renamed["modules"][1]["depends_on"] = ["rule-store"]
    c, architect, _ = council([renamed, proposal()], [review("approve"), review("approve")])
    outcome = c.run(
        {**OLD_REQUIREMENTS, "project_name": "x"},
        organization_id="org-1",
        actor_id="owner",
        run_key="t",
        change=change(changed=["REG-03"]),
    )
    assert outcome["change_mode"] == {"used": True, "prompt": fake.ref}
    first = architect.prompts[0]
    assert "Revise only what the change requires." in first and "previous_architecture" in first
    assert "requirements_change" in first
    # The renamed module is caught by the fact check and revised away.
    assert any(f["code"] == "module_not_kept" for f in outcome["rounds"][0]["fact_check"])
    assert outcome["status"] == "agreed"
    assert outcome["agent_jobs"][0]["prompt_version"] == fake.ref


def test_a_new_pipeline_on_a_project_with_contracts_carries_the_change() -> None:
    previous = {
        "requirements": OLD_REQUIREMENTS,
        "architecture": {"council": {"proposal": proposal()}},
        "contracts": {"council": {"proposal": {"modules": [], "acceptance_criteria": []}}},
        "work_plan": {"milestone_id": "h-M1", "packages": []},
    }
    new = {"requirements": [*OLD_REQUIREMENTS["requirements"][:2], {"id": "REG-04", "description": "Eksport"}]}
    built = change_mode.build_change(previous, new, from_workflow="wf-1")
    assert built["diff"] == {"added": ["REG-04"], "changed": [], "removed": ["REG-03"]}
    assert built["previous_requirement_ids"] == ["REG-01", "REG-02", "REG-03"]
    assert built["previous_work_plan"]["milestone_id"] == "h-M1"
    assert change_mode.change_of({"change": built}) == built
    assert change_mode.build_change({"requirements": OLD_REQUIREMENTS}, new, from_workflow="wf-1") is None
    assert change_mode.change_of({}) is None


def test_the_change_prompts_are_proposed_and_not_in_use() -> None:
    """Decision 42: written as drafts; nothing uses them until the board approves."""
    from domain.prompt_registry import PromptRegistry, PromptRegistryError, PromptStatus

    registry = PromptRegistry.load()
    for role, purpose, _ in change_mode.CHANGE_PROMPTS.values():
        versions = registry.versions(role, purpose)
        assert [v.status for v in versions] == [PromptStatus.PROPOSED]
        assert registry.in_use(role, purpose) is None
    with pytest.raises(PromptRegistryError):
        registry.active("architect", "revise_architecture")
