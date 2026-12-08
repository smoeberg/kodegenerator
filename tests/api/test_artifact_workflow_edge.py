"""Workflow-edge request validation on the artifact/certificate control plane."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from api.endpoints.artifact_acceptances import ArtifactAcceptanceCreateRequest
from api.endpoints.delivery_certificates import DeliveryCertificationRequest


def _acceptance_request(**overrides) -> dict:
    payload = {
        "command_id": "accept-command",
        "organization_id": "org-1",
        "manifest_ids": ["a" * 64, "b" * 64],
        "acceptance_assertion": "accept_exact_multi_spec_artifact_bundle",
        "rationale": "",
    }
    payload.update(overrides)
    return payload


def _certificate_request(**overrides) -> dict:
    payload = {
        "command_id": "certify-command",
        "organization_id": "org-1",
        "candidate": {},
    }
    payload.update(overrides)
    return payload


def test_acceptance_request_accepts_a_canonical_workflow_edge() -> None:
    request = ArtifactAcceptanceCreateRequest(**_acceptance_request(workflow_id="wf-1"))

    assert request.workflow_id == "wf-1"


def test_acceptance_request_defaults_to_an_edgeless_command() -> None:
    request = ArtifactAcceptanceCreateRequest(**_acceptance_request())

    assert request.workflow_id is None


@pytest.mark.parametrize("workflow_id", ["", " wf-1", "wf-1 ", "wf 1", "   "])
def test_acceptance_request_rejects_a_non_canonical_workflow_edge(
    workflow_id: str,
) -> None:
    with pytest.raises(ValidationError):
        ArtifactAcceptanceCreateRequest(
            **_acceptance_request(workflow_id=workflow_id)
        )


def test_certificate_request_accepts_a_canonical_workflow_edge() -> None:
    request = DeliveryCertificationRequest(**_certificate_request(workflow_id="wf-1"))

    assert request.workflow_id == "wf-1"


def test_certificate_request_defaults_to_an_edgeless_command() -> None:
    request = DeliveryCertificationRequest(**_certificate_request())

    assert request.workflow_id is None


@pytest.mark.parametrize("workflow_id", ["", " wf-1", "wf-1 ", "wf 1", "   "])
def test_certificate_request_rejects_a_non_canonical_workflow_edge(
    workflow_id: str,
) -> None:
    with pytest.raises(ValidationError):
        DeliveryCertificationRequest(
            **_certificate_request(workflow_id=workflow_id)
        )
