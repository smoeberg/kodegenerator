"""The impact of a requirements change (decision 49, change run steps 1-2)."""

from domain.requirement_impact import impact

OLD = {
    "requirements": [
        {"id": "REG-01", "description": "Regler"},
        {"id": "REG-02", "description": "Versioner"},
        {"id": "REG-03", "description": "Målinger"},
    ],
    "non_functional_requirements": [{"id": "NFR-01", "description": "Testsuiten består"}],
}
CONTRACTS = {
    "modules": [
        {"module_id": "rules", "requirement_ids": ["REG-01", "REG-02"]},
        {"module_id": "metrics", "requirement_ids": ["REG-03"]},
    ],
    "acceptance_criteria": [
        {"id": "AC-REG-01-1", "requirement_id": "REG-01"},
        {"id": "AC-REG-02-1", "requirement_id": "REG-02"},
        {"id": "AC-REG-03-1", "requirement_id": "REG-03"},
    ],
}
PLAN = {
    "milestone_id": "h-M1",
    "packages": [
        {"logical_task_id": "T0", "requirement_ids": ["REG-01", "REG-02"]},
        {"logical_task_id": "T1", "requirement_ids": ["REG-03"]},
        {"logical_task_id": "T2", "requirement_ids": ["REG-02"]},
    ],
}
MILESTONE = {"milestone_id": "h-M1", "status": "running", "packages": {"T0": {"status": "merged"}, "T1": {"status": "merged"}, "T2": {"status": "pending"}}}


def changed(**updates):
    new = {**OLD, "requirements": [dict(r) for r in OLD["requirements"]]}
    for rid, description in updates.items():
        for r in new["requirements"]:
            if r["id"] == rid:
                r["description"] = description
    return new


def test_a_changed_requirement_is_traced_to_modules_criteria_and_packages() -> None:
    report = impact(OLD, changed(**{"REG-02": "Versioner med godkendelse"}), contracts=CONTRACTS, plan=PLAN, milestone=MILESTONE)
    assert report["diff"] == {"added": [], "changed": ["REG-02"], "removed": []}
    item = report["requirements"][0]
    assert item["modules"] == ["rules"] and item["criteria"] == ["AC-REG-02-1"]
    assert {p["package"]: p["status"] for p in item["packages"]} == {"T0": "merged", "T2": "pending"}
    assert report["packages"] == {"rebuild": ["T0"], "replan": ["T2"], "unaffected": ["T1"]}
    assert report["contracts"]["criteria_to_change"] == ["AC-REG-02-1"]
    assert report["architecture"]["review"] is False
    assert report["milestone"]["applies"] == "ved næste sprintstart"
    assert any("T0" in line for line in report["summary"])


def test_added_removed_and_quality_changes_ask_the_architecture_to_look_again() -> None:
    new = {
        "requirements": [r for r in OLD["requirements"] if r["id"] != "REG-03"] + [{"id": "REG-04", "description": "Eksport"}],
        "non_functional_requirements": [{"id": "NFR-01", "description": "Testsuiten består med 80 procent dækning"}],
    }
    report = impact(OLD, new, contracts=CONTRACTS, plan=PLAN, milestone=MILESTONE)
    assert report["diff"] == {"added": ["REG-04"], "changed": ["NFR-01"], "removed": ["REG-03"]}
    assert report["architecture"]["review"] is True
    why = " ".join(report["architecture"]["why"])
    assert "REG-04" in why and "REG-03" in why and "kvalitetskrav" in why
    assert report["contracts"]["criteria_to_remove"] == ["AC-REG-03-1"]
    assert report["packages"]["rebuild"] == ["T1"]  # delivered code of a removed requirement


def test_before_any_contracts_only_the_requirements_change() -> None:
    report = impact(OLD, changed(**{"REG-01": "x"}))
    assert report["has_pipeline"] is False
    assert report["summary"][-1].startswith("Projektet har endnu ingen kontrakter")
