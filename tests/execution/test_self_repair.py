"""The self-repair chain's pure logic (GAP-SD-02/03).

Diagnosis reads only documented signals; only a classified code failure
becomes an automatic repair; the verifier must be independent; the
evidence is a recorded, passed receipt. Everything else fails closed.
"""

from __future__ import annotations

import dataclasses

import pytest

from execution.self_repair import (
    Diagnosis,
    RepairAction,
    SelfRepairError,
    build_repair_assignment,
    diagnose_incident,
    verify_repair_assignment,
)

INCIDENT = {
    "incident_id": "inc-1",
    "execution_id": "exec-1",
    "receipt_id": "rcp-1",
    "milestone_id": "m-1",
    "stage": "tests",
    "summary": "tests failed on abcdef123456 exit 1",
    "status": "open",
    "lifecycle_version": 1,
}

PASSED_RECEIPT = {
    "receipt_id": "rcp-2",
    "execution_id": "exec-2",
    "milestone_id": "m-1",
    "stage": "tests",
    "status": "passed",
    "exit_code": 0,
    "candidate": {
        "commit_sha": "c" * 40,
        "tree_sha": "d" * 40,
        "commit_sha_after": "c" * 40,
        "tree_sha_after": "d" * 40,
        "working_tree_sha256_before": "e" * 64,
        "working_tree_sha256_after": "e" * 64,
        "unchanged": True,
    },
}


REPAIRED_COMMIT = "c" * 40
REPAIRED_TREE = "d" * 40


def _assignment(diagnosis: Diagnosis, *, repaired: bool = True) -> "object":
    assignment = build_repair_assignment(
        diagnosis,
        organization_id="org-1",
        failed_commit_sha="a" * 40,
        failed_tree_sha="b" * 40,
        repair_producer="anthropic",
        verifier_producer="openai",
        created_by="worker-1",
    )
    if repaired:
        assignment = dataclasses.replace(
            assignment,
            repair_candidate_commit_sha=REPAIRED_COMMIT,
            repair_candidate_tree_sha=REPAIRED_TREE,
        )
    return assignment


def test_a_classified_code_failure_becomes_an_automatic_repair() -> None:
    diagnosis = diagnose_incident(
        INCIDENT, exit_code=1, failed_tests={"failed": ["tests/test_x.py::test_a"]}
    )
    assert diagnosis.origin.name.lower() == "code"
    assert diagnosis.action is RepairAction.REWORK_DELIVERY
    assert diagnosis.requires_human is False
    assert diagnosis.acceptance_tests == ("tests/test_x.py::test_a",)
    assert diagnosis.diagnosis_sha256


def test_an_unclassifiable_failure_is_never_repaired() -> None:
    diagnosis = diagnose_incident({**INCIDENT, "stage": "unknown"})
    assert diagnosis.origin.name.lower() == "unknown"
    assert diagnosis.action is RepairAction.ESCALATE_TO_BOARD
    assert diagnosis.requires_human is True
    with pytest.raises(SelfRepairError, match="not an automatic repair"):
        _assignment(diagnosis)


def test_an_environment_failure_goes_to_the_operator() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=127)
    assert diagnosis.origin.name.lower() == "environment"
    assert diagnosis.action is RepairAction.REPAIR_ENVIRONMENT
    assert diagnosis.requires_human is True


def test_an_agent_failure_goes_to_a_rerun() -> None:
    diagnosis = diagnose_incident({**INCIDENT, "stage": "coder"}, exit_code=2)
    assert diagnosis.origin.name.lower() == "agent"
    assert diagnosis.action is RepairAction.RERUN_AGENT


def test_acceptance_tests_are_deduplicated_and_bounded() -> None:
    diagnosis = diagnose_incident(
        INCIDENT,
        exit_code=1,
        failed_tests={
            "failed": ["t::a", "t::a", ""] + [f"t::{i}" for i in range(300)]
        },
    )
    assert len(diagnosis.acceptance_tests) == 200
    assert diagnosis.acceptance_tests[0] == "t::a"
    assert len(set(diagnosis.acceptance_tests)) == len(diagnosis.acceptance_tests)


def test_the_same_signals_yield_the_same_sealed_diagnosis() -> None:
    first = diagnose_incident(INCIDENT, exit_code=1, detail="boom")
    second = diagnose_incident(INCIDENT, exit_code=1, detail="boom")
    assert first.diagnosis_sha256 == second.diagnosis_sha256


def test_the_assignment_id_is_deterministic_and_idempotent() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    first = _assignment(diagnosis)
    second = _assignment(diagnosis)
    assert first.assignment_id == second.assignment_id
    assert first.failed_commit_sha == "a" * 40
    assert first.failed_tree_sha == "b" * 40


def test_a_repairer_cannot_appoint_its_own_inspector() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    with pytest.raises(SelfRepairError, match="another producer"):
        build_repair_assignment(
            diagnosis,
            organization_id="org-1",
            failed_commit_sha="a" * 40,
            failed_tree_sha="b" * 40,
            repair_producer="anthropic",
            verifier_producer="anthropic",
            created_by="worker-1",
        )


def test_nobody_on_the_repair_producer_verifies_the_repair() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    with pytest.raises(SelfRepairError, match="own repair"):
        verify_repair_assignment(
            assignment,
            verifier_actor="worker-1",
            verifier_producer="anthropic",
            evidence_receipt=PASSED_RECEIPT,
        )


def test_verification_requires_the_appointed_producer() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    with pytest.raises(SelfRepairError, match="appointed independent producer"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="mistral",
            evidence_receipt=PASSED_RECEIPT,
        )


def test_verification_requires_a_passed_receipt() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    with pytest.raises(SelfRepairError, match="passed execution receipt"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt={**PASSED_RECEIPT, "status": "failed"},
        )


def test_verification_evidence_is_stage_and_milestone_bound() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    with pytest.raises(SelfRepairError, match="stage"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt={**PASSED_RECEIPT, "stage": "coder"},
        )
    with pytest.raises(SelfRepairError, match="milestone"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt={**PASSED_RECEIPT, "milestone_id": "m-2"},
        )


def test_an_independent_verification_with_passing_evidence_succeeds() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    verification = verify_repair_assignment(
        assignment,
        verifier_actor="auditor-1",
        verifier_producer="openai",
        evidence_receipt=PASSED_RECEIPT,
    )
    assert verification["verified_by"] == "auditor-1"
    assert verification["evidence_receipt_id"] == "rcp-2"
    assert verification["independence"]["verifier_is_not_repairer"] is True


def test_verification_requires_the_recorded_repair_candidate() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis, repaired=False)
    with pytest.raises(SelfRepairError, match="no recorded repair candidate"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt=PASSED_RECEIPT,
        )


def test_verification_is_bound_to_the_recorded_repair_candidate() -> None:
    """A passed receipt for any other candidate is not evidence of this repair."""
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    other = {
        **PASSED_RECEIPT,
        "candidate": {
            **PASSED_RECEIPT["candidate"],
            "commit_sha": "9" * 40,
            "tree_sha": "8" * 40,
            "commit_sha_after": "9" * 40,
            "tree_sha_after": "8" * 40,
        },
    }
    with pytest.raises(SelfRepairError, match="recorded repair candidate"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt=other,
        )


def test_verification_rejects_the_original_failed_candidate() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    stale = {
        **PASSED_RECEIPT,
        "candidate": {
            **PASSED_RECEIPT["candidate"],
            "commit_sha": "a" * 40,
            "tree_sha": "b" * 40,
            "commit_sha_after": "a" * 40,
            "tree_sha_after": "b" * 40,
        },
    }
    with pytest.raises(SelfRepairError, match="not bound to a repaired candidate"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt=stale,
        )


def test_verification_rejects_candidate_mutation_and_nonzero_exit() -> None:
    diagnosis = diagnose_incident(INCIDENT, exit_code=1)
    assignment = _assignment(diagnosis)
    changed = {
        **PASSED_RECEIPT,
        "candidate": {
            **PASSED_RECEIPT["candidate"],
            "unchanged": False,
            "commit_sha_after": "f" * 40,
        },
    }
    with pytest.raises(SelfRepairError, match="changed during verification"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt=changed,
        )
    with pytest.raises(SelfRepairError, match="exit code 0"):
        verify_repair_assignment(
            assignment,
            verifier_actor="auditor-1",
            verifier_producer="openai",
            evidence_receipt={**PASSED_RECEIPT, "exit_code": 1},
        )
