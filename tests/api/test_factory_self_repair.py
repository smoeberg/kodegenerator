"""The self-repair chain through the real store and router (GAP-SD-02/03).

Runs against a real (SQLite) DOR database migrated to head, so migration
044 is exercised too: diagnose an incident, create its controlled repair
assignment, and verify it with recorded, passing evidence - fail-closed
on independence, tenancy and evidence at every step.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.auth import User
from api.dependencies import get_dor, get_factory_run_store, get_worker_identity_store
from api.endpoints import factory_runs
from domain.actor import Actor, ActorType
from domain.organization import Organization
from infrastructure.persistence.factory_run_store import FactoryRunStore
from infrastructure.persistence.models import OrganizationMembershipModel
from infrastructure.runtime.db import build_session_factory
from runtime.core import DORRuntime
from services.factory_api_client import ApiMilestoneStore, FactoryApi
from services.worker_identity import WorkerIdentityStore

CREDENTIAL = "w" * 48
USERS = {
    "token-alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "token-bob": User(username="bob", organization_id="org-b", full_name="bob"),
    "token-carol": User(username="carol", organization_id="org-a", full_name="carol"),
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DOR_JWT_SECRET_KEY", "self-repair-test-secret-0123456789")
    url = f"sqlite:///{tmp_path / 'dor.db'}"
    runtime = DORRuntime(url)
    runtime.boot()
    now = datetime.now(timezone.utc)
    runtime.create_organization(Organization(id="org-a", name="org-a"))
    runtime.create_organization(Organization(id="org-b", name="org-b"))
    for org, user, admin in (
        ("org-a", "alice", True),
        ("org-b", "bob", True),
        ("org-a", "carol", False),
    ):
        runtime.register_actor(
            Actor(id=user, type=ActorType.HUMAN, identity=user), organization_id=org
        )
        with runtime.database.session() as session:
            session.add(
                OrganizationMembershipModel(
                    username=user,
                    organization_id=org,
                    is_admin=admin,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

    def fake_user(token: str) -> User:
        if token not in USERS:
            raise HTTPException(
                status_code=401, detail="Could not validate credentials"
            )
        return USERS[token]

    monkeypatch.setattr(factory_runs, "authenticate_access_token", fake_user)
    sessions = build_session_factory(url)
    app = FastAPI()
    app.include_router(factory_runs.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_factory_run_store] = lambda: FactoryRunStore(sessions)
    app.dependency_overrides[get_worker_identity_store] = lambda: WorkerIdentityStore(
        sessions
    )
    return TestClient(app), sessions


def base(org: str = "org-a") -> str:
    return f"/api/v1/factory/organizations/{org}"


def register(client, org="org-a", token="token-alice", service="factory-athos"):
    return client.post(
        f"{base(org)}/workers",
        json={"service_id": service, "credential": CREDENTIAL},
        headers={"Authorization": f"Bearer {token}"},
    )


def worker_token(client, org="org-a", service="factory-athos") -> str:
    """Sign in through the real worker-token endpoint for worker-only calls."""
    response = client.post(
        f"{base(org)}/worker-token",
        json={
            "service_id": service,
            "instance_id": "athos",
            "credential": CREDENTIAL,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def record_candidate(
    client,
    assignment_id: str,
    *,
    commit_sha: str = "d" * 40,
    tree_sha: str = "e" * 40,
) -> dict:
    """The worker chain records the delivered repair's own candidate."""
    response = client.post(
        f"{base()}/repair-assignments/{assignment_id}/candidate",
        json={"commit_sha": commit_sha, "tree_sha": tree_sha},
        headers={"Authorization": f"Bearer {worker_token(client)}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def worker(client, org="org-a", service="factory-athos") -> FactoryApi:
    return FactoryApi(
        "http://testserver",
        org,
        service_id=service,
        credential=CREDENTIAL,
        instance_id="athos",
        session=client,
    )


def _manifest(
    execution_id: str,
    receipt_id: str,
    status: str,
    exit_code: int | None,
    stage: str = "tests",
):
    import hashlib

    return {
        "schema_version": 1,
        "receipt_id": receipt_id,
        "execution_id": execution_id,
        "milestone_id": "M1",
        "requested_actor_id": "alice",
        "stage": stage,
        "candidate": {
            # A passed receipt represents the repaired candidate; a failed
            # receipt remains bound to the original candidate.
            "commit_sha": ("d" if status == "passed" else "a") * 40,
            "tree_sha": ("e" if status == "passed" else "b") * 40,
            "commit_sha_after": ("d" if status == "passed" else "a") * 40,
            "tree_sha_after": ("e" if status == "passed" else "b") * 40,
            "working_tree_sha256_before": "c" * 64,
            "working_tree_sha256_after": "c" * 64,
            "unchanged": True,
        },
        "runner": {"id": "dor-milestone-suite/1", "sandbox": "bubblewrap-process"},
        "command": ["python", "-m", "pytest"],
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": "2026-12-01T10:01:00+00:00",
        "timeout_seconds": 3600,
        "status": status,
        "exit_code": exit_code,
        "output_sha256": hashlib.sha256(b"out").hexdigest(),
        "output_bytes": 3,
        "ignored": [],
    }


def _incident_id(client, org="org-a", token="token-alice") -> str:
    admin = {"Authorization": f"Bearer {token}"}
    incidents = client.get(
        f"{base(org)}/milestones/M1/incidents", headers=admin
    ).json()["incidents"]
    assert incidents, "the failed receipt must have opened an incident"
    return incidents[0]["incident_id"]


def _open_incident(client, api) -> str:
    register(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    api.record_execution_receipt(_manifest("execution-001", "receipt-001", "failed", 1))
    return _incident_id(client)


def test_the_chain_diagnoses_assigns_and_verifies_with_evidence(setup) -> None:
    """The full controlled loop: incident → diagnosis → opdrag → verification."""
    client, _ = setup
    api = worker(client)
    incident_id = _open_incident(client, api)
    admin = {"Authorization": "Bearer token-alice"}

    # Diagnose: the project's own tests ran and failed -> an automatic repair.
    diagnosed = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={
            "exit_code": 1,
            "detail": "1 failed",
            "failed_tests": {"failed": ["tests/test_a.py::test_one"]},
        },
        headers=admin,
    )
    assert diagnosed.status_code == 200
    diagnosis = diagnosed.json()
    assert diagnosis["origin"] == "code"
    assert diagnosis["action"] == "rework_delivery"
    assert diagnosis["requires_human"] is False
    assert diagnosis["acceptance_tests"] == ["tests/test_a.py::test_one"]

    # The same signals yield the same sealed diagnosis, never a duplicate.
    again = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={
            "exit_code": 1,
            "detail": "1 failed",
            "failed_tests": {"failed": ["tests/test_a.py::test_one"]},
        },
        headers=admin,
    )
    assert again.status_code == 200
    assert again.json()["diagnosis_id"] == diagnosis["diagnosis_id"]
    listed = client.get(
        f"{base()}/incidents/{incident_id}/diagnoses", headers=admin
    ).json()["diagnoses"]
    assert [d["diagnosis_id"] for d in listed] == [diagnosis["diagnosis_id"]]

    # The verifier producer may not be the repairer's producer.
    same = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "anthropic"},
        headers=admin,
    )
    assert same.status_code == 422

    assigned = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assert assigned.status_code == 200
    assignment = assigned.json()
    assert assignment["status"] == "open"
    assert assignment["failed_commit_sha"] == "a" * 40
    assert assignment["acceptance_tests"] == ["tests/test_a.py::test_one"]

    # A retry of the same opdrag is idempotent.
    retried = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assert retried.json()["assignment_id"] == assignment["assignment_id"]

    # The worker chain records the delivered repair's own candidate, once,
    # before any verification is accepted.
    recorded = record_candidate(client, assignment["assignment_id"])
    assert recorded["repair_candidate_commit_sha"] == "d" * 40
    assert recorded["lifecycle_version"] == 2

    # The verifier needs recorded, passing evidence from DOR itself.
    api.record_execution_receipt(_manifest("execution-002", "receipt-002", "passed", 0))
    wrong_producer = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={
            "verifier_producer": "mistral",
            "evidence_receipt_id": "receipt-002",
        },
        headers=admin,
    )
    assert wrong_producer.status_code == 422

    verified = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "receipt-002"},
        headers=admin,
    )
    assert verified.status_code == 200
    verified_json = verified.json()
    assert verified_json["status"] == "verified"
    assert verified_json["lifecycle_version"] == 3
    assert verified_json["verified_by"] == "alice"
    assert verified_json["evidence_receipt_id"] == "receipt-002"

    # A second verification loses: the lifecycle is one step.
    duplicate = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "receipt-002"},
        headers=admin,
    )
    assert duplicate.status_code == 422

    # Closed loop: the verified repair resolved its incident in the same
    # transaction, audited in the incident's append-only history.
    assert verified_json["incident"]["status"] == "resolved"
    incident_detail = client.get(
        f"{base()}/incidents/{incident_id}", headers=admin
    ).json()
    assert incident_detail["status"] == "resolved"
    last = incident_detail["transitions"][-1]
    assert last["to_status"] == "resolved"
    assert assignment["assignment_id"] in last["note"]
    assert "receipt-002" in last["note"]


def test_a_resolved_incident_refuses_verification_fail_closed(setup) -> None:
    """A repair cannot verify against an incident the board already closed."""
    client, _ = setup
    api = worker(client)
    incident_id = _open_incident(client, api)
    admin = {"Authorization": "Bearer token-alice"}
    diagnosed = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={"exit_code": 1, "failed_tests": {"failed": ["t::one"]}},
        headers=admin,
    )
    diagnosis = diagnosed.json()
    assigned = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assignment = assigned.json()

    # The board resolves the incident by hand before any repair is verified.
    resolved = client.post(
        f"{base()}/incidents/{incident_id}/transitions",
        json={"to_status": "resolved", "note": "fixed by hand"},
        headers=admin,
    )
    assert resolved.status_code == 200

    api.record_execution_receipt(_manifest("execution-002", "receipt-002", "passed", 0))
    refused = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "receipt-002"},
        headers=admin,
    )
    assert refused.status_code == 409
    state = client.get(
        f"{base()}/repair-assignments/{assignment['assignment_id']}", headers=admin
    ).json()
    assert state["status"] == "open"


def test_an_environment_failure_is_never_an_automatic_repair(setup) -> None:
    client, _ = setup
    api = worker(client)
    incident_id = _open_incident(client, api)
    admin = {"Authorization": "Bearer token-alice"}
    api.record_execution_receipt(
        _manifest("execution-000", "receipt-000", "failed", 1, stage="workspace")
    )
    diagnosed = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={"exit_code": 127},
        headers=admin,
    )
    assert diagnosed.status_code == 200
    diagnosis = diagnosed.json()
    assert diagnosis["action"] == "repair_environment"
    assert diagnosis["requires_human"] is True
    refused = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assert refused.status_code == 422


def test_the_chain_respects_tenancy_and_administration(setup) -> None:
    client, _ = setup
    api = worker(client)
    incident_id = _open_incident(client, api)
    admin = {"Authorization": "Bearer token-alice"}
    member = {"Authorization": "Bearer token-carol"}
    bob = {"Authorization": "Bearer token-bob"}

    # A non-admin member cannot diagnose; only the board decides.
    forbidden = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={"exit_code": 1},
        headers=member,
    )
    assert forbidden.status_code == 403

    diagnosed = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={"exit_code": 1, "failed_tests": {"failed": ["t::one"]}},
        headers=admin,
    )
    diagnosis = diagnosed.json()
    assigned = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assignment = assigned.json()

    # Another organization sees nothing, and strangers are refused outright.
    register(client, org="org-b", token="token-bob", service="factory-bob")
    assert client.get(
        f"{base('org-b')}/incidents/{incident_id}/diagnoses", headers=bob
    ).json()["diagnoses"] == []
    assert client.get(
        f"{base('org-b')}/repair-assignments/{assignment['assignment_id']}",
        headers=bob,
    ).status_code == 404
    assert client.get(
        f"{base('org-b')}/repair-assignments/{assignment['assignment_id']}",
        headers=admin,
    ).status_code == 403

    # Unknown ids are 404, never guesses.
    assert client.get(f"{base()}/diagnoses/no-such", headers=admin).status_code == 404
    assert (
        client.post(
            f"{base()}/incidents/no-such/diagnoses",
            json={"exit_code": 1},
            headers=admin,
        ).status_code
        == 404
    )


def test_verification_evidence_is_stage_and_milestone_bound(setup) -> None:
    client, _ = setup
    api = worker(client)
    incident_id = _open_incident(client, api)
    admin = {"Authorization": "Bearer token-alice"}
    diagnosed = client.post(
        f"{base()}/incidents/{incident_id}/diagnoses",
        json={"exit_code": 1, "failed_tests": {"failed": ["t::one"]}},
        headers=admin,
    )
    diagnosis = diagnosed.json()
    assigned = client.post(
        f"{base()}/diagnoses/{diagnosis['diagnosis_id']}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assignment = assigned.json()

    # The worker chain records the delivered candidate; a passing receipt
    # for another stage is still not evidence for this repair.
    record_candidate(client, assignment["assignment_id"])
    api.record_execution_receipt(
        _manifest("execution-002", "receipt-002", "passed", 0, stage="coder")
    )
    wrong_stage = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "receipt-002"},
        headers=admin,
    )
    assert wrong_stage.status_code == 422
    state = client.get(
        f"{base()}/repair-assignments/{assignment['assignment_id']}", headers=admin
    ).json()
    assert state["status"] == "open"
