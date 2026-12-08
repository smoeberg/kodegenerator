"""Stores persist the authoritative workflow edge on acceptances and certificates.

Migration 048: the workflow_id edge is set only at write time, validated
canonical, and never guessed. Replay with a contradicting edge is refused;
edgeless rows remain organization-keyed.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from infrastructure.persistence.artifact_acceptance_store import (
    ArtifactAcceptanceStore,
)
from infrastructure.persistence.delivery_certificate_store import (
    DeliveryCertificateStore,
)
from infrastructure.persistence.models import Base
from phase4.artifact_acceptance import build_multi_spec_artifact_acceptance
from phase4.delivery_certificate import (
    DeliveryArtifactFile,
    DeliveryVerificationCandidate,
)
from phase4.delivery_certification import (
    DeliveryCertificate,
    DeliveryCertificationResult,
)
from phase4.requirements_traceability import (
    CoverageClaim,
    PlanningRequirements,
    RequirementKind,
    build_requirement_traceability_manifest,
    canonical_planning_fingerprint,
)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sessions(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'artifact-edge.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _provenance(label: str) -> dict[str, str]:
    return {
        "intent_id": f"intent-{label}",
        "content_fingerprint": _digest(f"onboarding-{label}"),
        "report_id": _digest(f"report-{label}"),
        "audit_request_fingerprint": _digest(f"audit-request-{label}"),
        "manifest_id": _digest(f"manifest-{label}"),
        "evidence_bundle_id": _digest(f"bundle-{label}"),
        "commit_sha": "abc123",
        "repository": "owner/repo",
        "purpose": "feature",
        "recommendation": "proceed",
    }


def _spec(label: str):
    provenance = _provenance(label)
    requirements = PlanningRequirements(
        objective=f"Objective {label}",
        acceptance_criteria=f"Acceptance {label}",
        constraints="Preserve governance boundaries.",
    )
    plan_fingerprint = canonical_planning_fingerprint(provenance, requirements)
    candidate = DeliveryVerificationCandidate(
        organization_id="org-1",
        repository="owner/repo",
        intent_id=provenance["intent_id"],
        onboarding_content_fingerprint=provenance["content_fingerprint"],
        audit_report_id=provenance["report_id"],
        audit_request_fingerprint=provenance["audit_request_fingerprint"],
        audit_manifest_id=provenance["manifest_id"],
        audit_evidence_bundle_id=provenance["evidence_bundle_id"],
        audit_commit_sha=provenance["commit_sha"],
        plan_id=f"plan-{label}",
        plan_request_fingerprint=plan_fingerprint,
        proposal_id=_digest(f"proposal-{label}"),
        proposal_request_fingerprint=_digest(f"proposal-request-{label}"),
        apply_record_id=_digest(f"apply-record-{label}"),
        apply_request_fingerprint=_digest(f"apply-request-{label}"),
        artifact_id=_digest(f"artifact-{label}"),
        diff_sha256=_digest(f"diff-{label}"),
        baseline_fingerprint=_digest(f"baseline-{label}"),
        toolchain_fingerprint=_digest("toolchain"),
        files=(
            DeliveryArtifactFile(
                path="src/app.py",
                exists=True,
                sha256=_digest("same-file"),
                byte_count=42,
                mode=0o644,
            ),
        ),
        evidence_ids=(
            _digest(f"lint-{label}"),
            _digest(f"test-{label}"),
            _digest(f"build-{label}"),
        ),
    )
    certificate = DeliveryCertificate(
        candidate_id=candidate.candidate_id,
        organization_id=candidate.organization_id,
        repository=candidate.repository,
        result=DeliveryCertificationResult.PASS,
        reason_codes=("verified",),
        apply_record_id=candidate.apply_record_id,
        observed_workspace_fingerprint=_digest(f"workspace-{label}"),
        certified_by="admin",
        certified_at=datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc),
    )
    path = candidate.files[0].path
    claims = (
        CoverageClaim(
            kind=RequirementKind.OBJECTIVE,
            artifact_paths=(path,),
            rationale=f"Objective trace {label}",
        ),
        CoverageClaim(
            kind=RequirementKind.ACCEPTANCE_CRITERIA,
            artifact_paths=(path,),
            evidence_ids=(candidate.evidence_ids[1],),
            rationale=f"Acceptance trace {label}",
        ),
        CoverageClaim(
            kind=RequirementKind.CONSTRAINTS,
            artifact_paths=(path,),
            evidence_ids=(candidate.evidence_ids[0],),
            rationale=f"Constraints trace {label}",
        ),
    )
    manifest = build_requirement_traceability_manifest(
        certificate=certificate,
        candidate=candidate,
        plan_id=candidate.plan_id,
        planning_provenance=provenance,
        requirements=requirements,
        claims=claims,
        created_by="admin",
        created_at=datetime(2026, 9, 6, 16, 0, tzinfo=timezone.utc),
    )
    return manifest, certificate, candidate


def test_acceptance_store_persists_the_workflow_edge(tmp_path) -> None:
    sessions = _sessions(tmp_path)
    manifest_a, certificate_a, candidate_a = _spec("a")
    manifest_b, certificate_b, candidate_b = _spec("b")
    acceptance = build_multi_spec_artifact_acceptance(
        manifests=(manifest_a, manifest_b),
        certificates=(certificate_a, certificate_b),
        candidates=(candidate_a, candidate_b),
        accepted_by="admin",
        rationale="Edge acceptance",
    )

    with sessions() as session:
        row = ArtifactAcceptanceStore(session).add(
            command_id="accept-command",
            acceptance=acceptance,
            workflow_id="wf-1",
        )
        session.commit()
        assert row.workflow_id == "wf-1"
        replayed = ArtifactAcceptanceStore(session).get_for_command(
            organization_id="org-1", command_id="accept-command"
        )
        assert replayed is not None and replayed.workflow_id == "wf-1"


def test_certificate_store_persists_the_workflow_edge(tmp_path) -> None:
    sessions = _sessions(tmp_path)
    _, _, candidate = _spec("a")
    certificate = DeliveryCertificate(
        candidate_id=candidate.candidate_id,
        organization_id=candidate.organization_id,
        repository=candidate.repository,
        result=DeliveryCertificationResult.PASS,
        reason_codes=("verified",),
        apply_record_id=candidate.apply_record_id,
        observed_workspace_fingerprint=_digest("workspace"),
        certified_by="admin",
        certified_at=datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc),
    )

    with sessions() as session:
        row = DeliveryCertificateStore(session).add(
            command_id="certify-command",
            candidate=candidate,
            certificate=certificate,
            workflow_id="wf-1",
        )
        session.commit()
        assert row.workflow_id == "wf-1"
        replayed = DeliveryCertificateStore(session).get_for_command(
            organization_id="org-1", command_id="certify-command"
        )
        assert replayed is not None and replayed.workflow_id == "wf-1"


def test_certificate_store_defaults_to_an_edgeless_row(tmp_path) -> None:
    sessions = _sessions(tmp_path)
    _, _, candidate = _spec("a")
    certificate = DeliveryCertificate(
        candidate_id=candidate.candidate_id,
        organization_id=candidate.organization_id,
        repository=candidate.repository,
        result=DeliveryCertificationResult.PASS,
        reason_codes=("verified",),
        apply_record_id=candidate.apply_record_id,
        observed_workspace_fingerprint=_digest("workspace"),
        certified_by="admin",
        certified_at=datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc),
    )

    with sessions() as session:
        row = DeliveryCertificateStore(session).add(
            command_id="edgeless-command",
            candidate=candidate,
            certificate=certificate,
        )
        session.commit()
        assert row.workflow_id is None
