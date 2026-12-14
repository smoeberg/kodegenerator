"""The controlled self-repair chain (GAP-SD-02/03, issue #343).

From a registered incident (#353) the factory must be able to reach a
*verified* repair without ever letting the repairer approve its own work:

1. **Diagnose** - a pure read-model over the documented signals of the
   failed execution receipt (stage, exit code, recorded detail, failed
   test ids from the structured test results). It never guesses: an
   unclassifiable failure becomes ``escalate_to_board``, never a repair.
2. **Repair assignment** - only a classified ``code`` failure becomes a
   controlled repair delivery; environment failures go to the operator,
   agent failures to a rerun, everything unclassified to the board. The
   assignment is bound to the incident and carries the failed tests as
   its acceptance criteria.
3. **Independent verification** - a verifier from another producer than
   the repairer confirms the repair with a *recorded, passed* execution
   receipt from DOR itself. Client-asserted evidence is rejected.

Pure logic: no persistence, no I/O. The store (#387 conventions) and the
API wrap it; independence rules are enforced in both layers.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Mapping

from services.error_classification import FailureOrigin, classify_failure

MAX_ACCEPTANCE_TESTS = 200
MAX_ACCEPTANCE_TEST_ID_CHARS = 200


class SelfRepairError(RuntimeError):
    """The repair chain cannot proceed; fail-closed."""


class RepairAction(str, Enum):
    """What a diagnosis prescribes; only one action is automatic."""

    REWORK_DELIVERY = "rework_delivery"
    REPAIR_ENVIRONMENT = "repair_environment"
    RERUN_AGENT = "rerun_agent"
    ESCALATE_TO_BOARD = "escalate_to_board"


_ORIGIN_ACTIONS: dict[FailureOrigin, RepairAction] = {
    FailureOrigin.CODE: RepairAction.REWORK_DELIVERY,
    FailureOrigin.ENVIRONMENT: RepairAction.REPAIR_ENVIRONMENT,
    FailureOrigin.AGENT: RepairAction.RERUN_AGENT,
    FailureOrigin.UNKNOWN: RepairAction.ESCALATE_TO_BOARD,
}

#: Only this action becomes a controlled repair delivery. The operator
#: (environment) and the board (agent, unknown) own every other action.
AUTOMATIC_ACTIONS = frozenset({RepairAction.REWORK_DELIVERY})


@dataclass(frozen=True)
class Diagnosis:
    """One diagnosis, bound to the incident's immutable identity."""

    incident_id: str
    execution_id: str
    receipt_id: str
    milestone_id: str
    stage: str
    origin: FailureOrigin
    evidence: str
    action: RepairAction
    requires_human: bool
    acceptance_tests: tuple[str, ...] = ()
    diagnosis_sha256: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "execution_id": self.execution_id,
            "receipt_id": self.receipt_id,
            "milestone_id": self.milestone_id,
            "stage": self.stage,
            "origin": self.origin.name.lower(),
            "evidence": self.evidence,
            "action": self.action.value,
            "requires_human": self.requires_human,
            "acceptance_tests": list(self.acceptance_tests),
            "diagnosis_sha256": self.diagnosis_sha256,
        }


@dataclass(frozen=True)
class RepairAssignment:
    """One controlled repair delivery, bound to its diagnosis."""

    assignment_id: str
    organization_id: str
    incident_id: str
    diagnosis_sha256: str
    milestone_id: str
    stage: str
    failed_commit_sha: str
    failed_tree_sha: str
    acceptance_tests: tuple[str, ...]
    repair_producer: str
    verifier_producer: str
    created_by: str
    #: The delivered repair's own candidate. Empty until the trusted worker
    #: chain records it (record_repair_candidate); verification is refused
    #: while it is empty and refuses a receipt bound to any other candidate.
    repair_candidate_commit_sha: str = ""
    repair_candidate_tree_sha: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "assignment_id": self.assignment_id,
            "organization_id": self.organization_id,
            "incident_id": self.incident_id,
            "diagnosis_sha256": self.diagnosis_sha256,
            "milestone_id": self.milestone_id,
            "stage": self.stage,
            "failed_commit_sha": self.failed_commit_sha,
            "failed_tree_sha": self.failed_tree_sha,
            "acceptance_tests": list(self.acceptance_tests),
            "repair_producer": self.repair_producer,
            "verifier_producer": self.verifier_producer,
            "created_by": self.created_by,
        }


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _clean_acceptance_tests(
    failed_test_ids: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """Failed test ids from the structured test results, deduplicated, bounded."""
    if not failed_test_ids:
        return ()
    failed: list[str] = []
    if isinstance(failed_test_ids.get("failed"), list):
        failed = [str(test) for test in failed_test_ids["failed"]]
    tests: list[str] = []
    seen: set[str] = set()
    for test in failed:
        test = test[:MAX_ACCEPTANCE_TEST_ID_CHARS]
        if test and test not in seen:
            seen.add(test)
            tests.append(test)
        if len(tests) >= MAX_ACCEPTANCE_TESTS:
            break
    return tuple(tests)


def diagnose_incident(
    incident: Mapping[str, Any],
    *,
    exit_code: int | None = None,
    detail: str = "",
    failed_tests: Mapping[str, Any] | None = None,
) -> Diagnosis:
    """Diagnose one incident from documented signals only.

    ``incident`` is the store's incident dict (#353). The classification
    is the pure error classifier (A0 method): environment first, code
    only when the project's own tests ran and failed. An unclassifiable
    failure is escalated to the board - a diagnosis is never invented.
    """
    stage = str(incident.get("stage") or "unknown")
    classification = classify_failure(
        step=stage, status="failed", exit_code=exit_code, detail=detail
    )
    action = _ORIGIN_ACTIONS[classification.origin]
    acceptance = _clean_acceptance_tests(failed_tests)
    diagnosis = Diagnosis(
        incident_id=str(incident["incident_id"]),
        execution_id=str(incident["execution_id"]),
        receipt_id=str(incident["receipt_id"]),
        milestone_id=str(incident["milestone_id"]),
        stage=stage,
        origin=classification.origin,
        evidence=classification.evidence,
        action=action,
        requires_human=action is not RepairAction.REWORK_DELIVERY,
        acceptance_tests=acceptance,
    )
    return _sealed(diagnosis)


def _sealed(diagnosis: Diagnosis) -> Diagnosis:
    """The digest is over every documented fact, so retries are idempotent."""
    digest = _canonical_digest(
        {
            "kind": "dor-incident-diagnosis-v1",
            "incident_id": diagnosis.incident_id,
            "execution_id": diagnosis.execution_id,
            "receipt_id": diagnosis.receipt_id,
            "stage": diagnosis.stage,
            "origin": diagnosis.origin.name.lower(),
            "evidence": diagnosis.evidence,
            "action": diagnosis.action.value,
            "acceptance_tests": list(diagnosis.acceptance_tests),
        }
    )
    return replace(diagnosis, diagnosis_sha256=digest)


def build_repair_assignment(
    diagnosis: Diagnosis,
    *,
    organization_id: str,
    failed_commit_sha: str,
    failed_tree_sha: str,
    repair_producer: str,
    verifier_producer: str,
    created_by: str,
) -> RepairAssignment:
    """Turn a diagnosis into one controlled repair delivery.

    Fail-closed: only an automatic action (a classified code failure)
    becomes a repair delivery; the verifier must come from another
    producer than the repairer - a repair agent can never appoint its
    own inspector.
    """
    if diagnosis.action not in AUTOMATIC_ACTIONS:
        raise SelfRepairError(
            f"{diagnosis.action.value} is not an automatic repair: "
            "the operator or the board owns it"
        )
    for name, value in (
        ("failed_commit_sha", failed_commit_sha),
        ("failed_tree_sha", failed_tree_sha),
    ):
        if (
            not isinstance(value, str)
            or len(value) != 40
            or any(ch not in "0123456789abcdef" for ch in value)
        ):
            raise SelfRepairError(f"{name} must be a Git SHA")
    if not repair_producer or not verifier_producer:
        raise SelfRepairError("both the repairer and the verifier need a producer")
    if repair_producer == verifier_producer:
        raise SelfRepairError(
            "the verifier must come from another producer than the repairer"
        )
    assignment_id = _canonical_digest(
        {
            "kind": "dor-repair-assignment-v1",
            "organization_id": organization_id,
            "incident_id": diagnosis.incident_id,
            "diagnosis_sha256": diagnosis.diagnosis_sha256,
            "failed_commit_sha": failed_commit_sha,
            "failed_tree_sha": failed_tree_sha,
            "repair_producer": repair_producer,
            "verifier_producer": verifier_producer,
        }
    )[:16]
    return RepairAssignment(
        assignment_id=assignment_id,
        organization_id=organization_id,
        incident_id=diagnosis.incident_id,
        diagnosis_sha256=diagnosis.diagnosis_sha256,
        milestone_id=diagnosis.milestone_id,
        stage=diagnosis.stage,
        failed_commit_sha=failed_commit_sha,
        failed_tree_sha=failed_tree_sha,
        acceptance_tests=diagnosis.acceptance_tests,
        repair_producer=repair_producer,
        verifier_producer=verifier_producer,
        created_by=created_by,
    )


def verify_repair_assignment(
    assignment: RepairAssignment,
    *,
    verifier_actor: str,
    verifier_producer: str,
    evidence_receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Independent after-verification with evidence DOR itself recorded.

    Fail-closed on every rule: nobody on the repairer's producer may
    verify - not even the repair agent itself - and the verification
    must come from the producer appointed at assignment time; the
    evidence is a *recorded, passed* execution receipt for the same
    milestone and stage, bound to exactly the delivered repair candidate.
    """
    if not verifier_actor:
        raise SelfRepairError("the verification needs a named verifier")
    if verifier_producer == assignment.repair_producer:
        raise SelfRepairError(
            "the repairer's producer cannot verify its own repair"
        )
    if verifier_producer != assignment.verifier_producer:
        raise SelfRepairError(
            "the verification must come from the appointed independent producer"
        )
    if (
        not isinstance(assignment.failed_tree_sha, str)
        or len(assignment.failed_tree_sha) != 40
        or any(ch not in "0123456789abcdef" for ch in assignment.failed_tree_sha)
    ):
        raise SelfRepairError("repair assignment has no valid failed candidate tree")
    receipt_status = evidence_receipt.get("status")
    if receipt_status == "passed" and (
        type(evidence_receipt.get("exit_code")) is not int
        or evidence_receipt.get("exit_code") != 0
    ):
        raise SelfRepairError("a passed verification receipt must have exit code 0")
    candidate = evidence_receipt.get("candidate")
    if not isinstance(candidate, Mapping):
        raise SelfRepairError("verification receipt has no candidate binding")
    commit_sha = candidate.get("commit_sha")
    tree_sha = candidate.get("tree_sha")
    commit_sha_after = candidate.get("commit_sha_after")
    tree_sha_after = candidate.get("tree_sha_after")
    working_before = candidate.get("working_tree_sha256_before")
    working_after = candidate.get("working_tree_sha256_after")
    if any(
        not isinstance(value, str)
        or len(value) != 40
        or any(ch not in "0123456789abcdef" for ch in value)
        for value in (commit_sha, tree_sha, commit_sha_after, tree_sha_after)
    ):
        raise SelfRepairError("verification receipt has invalid candidate SHAs")
    if any(
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
        for value in (working_before, working_after)
    ):
        raise SelfRepairError("verification receipt has invalid working-tree digests")
    if (
        candidate.get("unchanged") is not True
        or commit_sha != commit_sha_after
        or tree_sha != tree_sha_after
        or working_before != working_after
    ):
        raise SelfRepairError("candidate changed during verification")
    if commit_sha == assignment.failed_commit_sha or tree_sha == assignment.failed_tree_sha:
        raise SelfRepairError("verification receipt is not bound to a repaired candidate")
    for name, value in (
        ("repair_candidate_commit_sha", assignment.repair_candidate_commit_sha),
        ("repair_candidate_tree_sha", assignment.repair_candidate_tree_sha),
    ):
        if (
            not isinstance(value, str)
            or len(value) != 40
            or any(ch not in "0123456789abcdef" for ch in value)
        ):
            raise SelfRepairError(
                "repair assignment has no recorded repair candidate: "
                "the worker chain must record the delivered candidate first"
            )
    if (
        commit_sha != assignment.repair_candidate_commit_sha
        or tree_sha != assignment.repair_candidate_tree_sha
    ):
        raise SelfRepairError(
            "verification receipt is not bound to the recorded repair candidate"
        )
    receipt_stage = evidence_receipt.get("stage")
    if receipt_status != "passed":
        raise SelfRepairError(
            "the verification evidence must be a passed execution receipt"
        )
    if receipt_stage != assignment.stage:
        raise SelfRepairError(
            f"the evidence is for stage {receipt_stage!r}, "
            f"the repair is for {assignment.stage!r}"
        )
    if str(evidence_receipt.get("milestone_id")) != assignment.milestone_id:
        raise SelfRepairError("the evidence belongs to another milestone")
    return {
        "assignment_id": assignment.assignment_id,
        "verified_by": verifier_actor,
        "evidence_receipt_id": str(evidence_receipt["receipt_id"]),
        "independence": {
            "verifier_is_not_repairer": verifier_actor != assignment.created_by,
            "verifier_producer": verifier_producer,
        },
    }
