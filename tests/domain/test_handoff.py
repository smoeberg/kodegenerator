"""GAP-30: explicit bot-to-bot handoff contract tests."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from domain.handoff import (
    HandoffContract,
    HandoffContractError,
    HandoffEvidence,
)

NOW = datetime(2030, 1, 1, 13, 0, tzinfo=timezone.utc)
COMMIT = "a" * 64
LOG = "sha256:" + "b" * 64


def handoff() -> HandoffContract:
    return HandoffContract(
        handoff_id="module-rules:a1",
        from_role="coder",
        to_role="controller",
        package_id="module-rules",
        inputs=(HandoffEvidence("commit", COMMIT),),
        outputs=(
            HandoffEvidence("commit", "c" * 64),
            HandoffEvidence("agent_log", LOG, "delivered"),
        ),
        sealed_at=NOW,
    )


def test_the_handoff_points_at_evidence_not_narrative() -> None:
    sealed = handoff()
    shown = sealed.as_dict()

    assert shown["from_role"] == "coder"
    assert shown["to_role"] == "controller"
    assert shown["inputs"] == [{"kind": "commit", "reference": COMMIT}]
    assert shown["outputs"][0] == {"kind": "commit", "reference": "c" * 64}
    assert shown["outputs"][1]["status"] == "delivered"
    assert len(sealed.fingerprint()) == 64


def test_the_fingerprint_binds_every_declared_field() -> None:
    base = handoff()

    changed_output = HandoffContract(
        handoff_id=base.handoff_id,
        from_role=base.from_role,
        to_role=base.to_role,
        package_id=base.package_id,
        inputs=base.inputs,
        outputs=(
            HandoffEvidence("commit", "d" * 64),
            HandoffEvidence("agent_log", LOG, "delivered"),
        ),
        sealed_at=NOW,
    )

    assert base.fingerprint() != changed_output.fingerprint()
    assert base.fingerprint() == handoff().fingerprint()


def test_sealing_without_inputs_or_outputs_fails_closed() -> None:
    with pytest.raises(HandoffContractError):
        HandoffContract(
            handoff_id="h",
            from_role="coder",
            to_role="controller",
            package_id="module-rules",
            inputs=(),
            outputs=(HandoffEvidence("commit", "c" * 64),),
            sealed_at=NOW,
        )
    with pytest.raises(HandoffContractError):
        HandoffContract(
            handoff_id="h",
            from_role="coder",
            to_role="controller",
            package_id="module-rules",
            inputs=(HandoffEvidence("commit", COMMIT),),
            outputs=(),
            sealed_at=NOW,
        )


def test_evidence_must_be_hash_referenced() -> None:
    with pytest.raises(HandoffContractError):
        HandoffEvidence("commit", "feature/some-branch")
    with pytest.raises(HandoffContractError):
        HandoffEvidence("narrative", COMMIT)


def test_a_handoff_never_runs_within_one_role() -> None:
    with pytest.raises(HandoffContractError):
        HandoffContract(
            handoff_id="h",
            from_role="coder",
            to_role="coder",
            package_id="module-rules",
            inputs=(HandoffEvidence("commit", COMMIT),),
            outputs=(HandoffEvidence("agent_log", LOG),),
            sealed_at=NOW,
        )


def test_duplicate_evidence_references_are_rejected() -> None:
    with pytest.raises(HandoffContractError):
        HandoffContract(
            handoff_id="h",
            from_role="coder",
            to_role="controller",
            package_id="module-rules",
            inputs=(HandoffEvidence("commit", COMMIT),),
            outputs=(HandoffEvidence("commit", COMMIT),),
            sealed_at=NOW,
        )


def test_naive_timestamps_are_refused() -> None:
    with pytest.raises(HandoffContractError):
        HandoffContract(
            handoff_id="h",
            from_role="coder",
            to_role="controller",
            package_id="module-rules",
            inputs=(HandoffEvidence("commit", COMMIT),),
            outputs=(HandoffEvidence("agent_log", LOG),),
            sealed_at=datetime(2030, 1, 1, 13, 0),
        )
