"""The queue and worker projection shows DOR's durable operational state.

Issue #348 layer: `runtime_queue_messages` and `worker_service_identities`
are tenant-keyed persisted sources, so they project honestly. Worker
freshness is derived at read time from persisted heartbeats
(`last_seen_at`, migration 046) — never guessed from queue leases.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints import execution_overview
from domain.actor import Actor, ActorType
from domain.organization import Organization
from infrastructure.persistence.models import (
    GovernedLLMCallModel,
    OrganizationMembershipModel,
)
from infrastructure.persistence.worker_identity_models import (
    WorkerServiceIdentityModel,
)
from infrastructure.runtime.queue import QueueMessageModel
from runtime.core import DORRuntime

USERS = {
    "alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "bob": User(username="bob", organization_id="org-b", full_name="bob"),
}


def _runtime(tmp_path, monkeypatch) -> DORRuntime:
    url = f"sqlite:///{tmp_path / 'queue-ops.db'}"
    monkeypatch.setenv("DOR_ENV", "development")
    monkeypatch.delenv("DOR_PIPELINE_STATE_ORGANIZATION_ID", raising=False)
    runtime = DORRuntime(url)
    runtime.boot()
    for organization_id in ("org-a", "org-b"):
        runtime.create_organization(
            Organization(id=organization_id, name=organization_id)
        )
    for user, organization_id in (("alice", "org-a"), ("bob", "org-b")):
        runtime.register_actor(
            Actor(id=user, type=ActorType.HUMAN, identity=user),
            organization_id=organization_id,
        )
        with runtime.database.session(organization_id) as session:
            now = datetime.now(timezone.utc)
            session.add(
                OrganizationMembershipModel(
                    username=user,
                    organization_id=organization_id,
                    is_admin=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()
    return runtime


def _seed_queue(runtime: DORRuntime) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-pending",
                workflow_id="wf-1",
                topic="domain",
                payload={"task_id": "t-1"},
                status="pending",
                attempts=0,
                available_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-leased",
                workflow_id="wf-2",
                topic="domain",
                payload={"task_id": "t-2"},
                status="leased",
                attempts=1,
                available_at=now,
                lease_until=now + timedelta(minutes=5),
                lease_id="lease-2",
                worker_id="worker-a",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-expired",
                workflow_id="wf-1",
                topic="arch",
                payload={"task_id": "t-3"},
                status="leased",
                attempts=2,
                available_at=now,
                lease_until=now - timedelta(minutes=5),
                lease_id="lease-3",
                worker_id="worker-a",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-dead",
                topic="security",
                payload={"task_id": "t-4"},
                status="dead_letter",
                attempts=5,
                available_at=now,
                last_error="worker crashed while verifying",
                created_at=now,
                updated_at=now,
            )
        )
        # Another tenant's message must never appear in org-a's projection.
        session.add(
            QueueMessageModel(
                organization_id="org-b",
                id="m-foreign",
                workflow_id="wf-1",
                topic="domain",
                payload={"task_id": "t-x"},
                status="pending",
                attempts=0,
                available_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def _seed_llm_calls(runtime: DORRuntime) -> None:
    """Seed three LLM call states plus another tenant's call."""
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            GovernedLLMCallModel(
                organization_id="org-a",
                idempotency_key="call-completed",
                prompt_fingerprint="f" * 64,
                status="completed",
                fencing_token="t" * 32,
                lease_expires_at=now,
                value={"answer": "secret-value"},
                provenance={"model": "secret-model"},
                failure_class=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            GovernedLLMCallModel(
                organization_id="org-a",
                idempotency_key="call-in-progress",
                prompt_fingerprint="a" * 64,
                status="in_progress",
                fencing_token="t" * 32,
                lease_expires_at=now + timedelta(minutes=3),
                failure_class=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            GovernedLLMCallModel(
                organization_id="org-a",
                idempotency_key="call-stale",
                prompt_fingerprint="b" * 64,
                status="in_progress",
                fencing_token="t" * 32,
                lease_expires_at=now - timedelta(minutes=3),
                failure_class="provider_timeout",
                created_at=now,
                updated_at=now,
            )
        )
        # Another tenant's call must never appear in org-a's projection.
        session.add(
            GovernedLLMCallModel(
                organization_id="org-b",
                idempotency_key="call-foreign",
                prompt_fingerprint="c" * 64,
                status="completed",
                fencing_token="t" * 32,
                lease_expires_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def _seed_worker_identities(runtime: DORRuntime) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            WorkerServiceIdentityModel(
                organization_id="org-a",
                service_id="worker-a",
                credential_hash="h" * 64,
                capabilities=["domain", "arch"],
                disabled=False,
                last_instance_id="inst-1",
                last_seen_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            WorkerServiceIdentityModel(
                organization_id="org-a",
                service_id="worker-stale",
                credential_hash="h" * 64,
                capabilities=["arch"],
                disabled=False,
                last_instance_id="inst-0",
                last_seen_at=now - timedelta(hours=1),
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            WorkerServiceIdentityModel(
                organization_id="org-a",
                service_id="worker-old",
                credential_hash="h" * 64,
                capabilities=["arch"],
                disabled=True,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def _client(runtime: DORRuntime, username: str) -> FastAPI:
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(execution_overview.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS[username]
    return TestClient(app)


def _queue_ops(client, organization_id: str, **params):
    query = {"organization_id": organization_id, **params}
    return client.get("/api/v1/execution/queue", params=query)


def test_the_queue_projection_is_tenant_scoped_and_honest(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_queue(runtime)
    _seed_worker_identities(runtime)
    client = _client(runtime, "alice")

    response = _queue_ops(client, "org-a")

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {
        "pending": 1,
        "leased": 2,
        "completed": 0,
        "dead_letter": 1,
        "unknown": 0,
        "total": 4,
    }
    by_id = {row["message_id"]: row for row in body["messages"]}
    assert set(by_id) == {"m-pending", "m-leased", "m-expired", "m-dead"}
    assert "m-foreign" not in by_id
    assert by_id["m-leased"]["lease_state"] == "active"
    assert by_id["m-expired"]["lease_state"] == "expired"
    assert by_id["m-pending"]["lease_state"] == "none"
    assert by_id["m-dead"]["last_error"] == "worker crashed while verifying"
    # Redaction: the payload (task ids) is never exposed.
    assert all("payload" not in row for row in body["messages"])
    assert body["worker_freshness"]["status"] == "derived"
    assert body["worker_freshness"]["fresh"] == 1
    assert body["worker_freshness"]["stale"] == 1
    assert body["worker_freshness"]["unknown"] == 1
    workers = {row["service_id"]: row for row in body["workers"]}
    assert workers["worker-a"]["freshness"] == "fresh"
    assert workers["worker-a"]["instance_id"] == "inst-1"
    assert workers["worker-a"]["last_seen_at"]
    assert workers["worker-stale"]["freshness"] == "stale"
    assert workers["worker-old"]["freshness"] == "unknown"
    assert workers["worker-old"]["instance_id"] is None
    assert body["freshness"]["fetched_at"]


def test_workflow_keyed_messages_carry_the_persisted_edge(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-workflow",
                topic="factory.work",
                payload={"work_package_id": "pkg-1"},
                status="pending",
                attempts=0,
                available_at=now,
                workflow_id="wf-1",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a").json()

    by_id = {row["message_id"]: row for row in body["messages"]}
    assert by_id["m-workflow"]["workflow_id"] == "wf-1"


def test_the_workflow_filter_returns_only_that_workflows_messages(
    tmp_path, monkeypatch
):
    """The workflow edge filters honestly; other tenants stay excluded."""
    runtime = _runtime(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        for message_id, workflow_id in (
            ("m-wf-a", "wf-1"),
            ("m-wf-b", "wf-2"),
            ("m-org-only", None),
        ):
            session.add(
                QueueMessageModel(
                    organization_id="org-a",
                    id=message_id,
                    topic="factory.work",
                    payload={"work_package_id": message_id},
                    status="pending",
                    attempts=0,
                    available_at=now,
                    workflow_id=workflow_id,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()
    with runtime.database.session("org-b") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-b",
                id="m-wf-foreign",
                topic="factory.work",
                payload={"work_package_id": "foreign"},
                status="pending",
                attempts=0,
                available_at=now,
                workflow_id="wf-1",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a", workflow_id="wf-1").json()

    assert [row["message_id"] for row in body["messages"]] == ["m-wf-a"]
    assert body["summary"] == {
        "pending": 1, "leased": 0, "completed": 0,
        "dead_letter": 0, "unknown": 0, "total": 1,
    }

    unfiltered = _queue_ops(client, "org-a").json()
    assert {row["message_id"] for row in unfiltered["messages"]} == {
        "m-wf-a", "m-wf-b", "m-org-only"
    }


def test_worker_identities_are_listed_with_disabled_state(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_worker_identities(runtime)
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a").json()

    workers = {worker["service_id"]: worker for worker in body["workers"]}
    assert set(workers) == {"worker-a", "worker-stale", "worker-old"}
    assert workers["worker-a"]["disabled"] is False
    assert workers["worker-a"]["capabilities"] == ["domain", "arch"]
    assert workers["worker-old"]["disabled"] is True
    # Credentials are never exposed.
    assert all("credential_hash" not in worker for worker in body["workers"])


def test_a_non_member_of_the_organization_is_forbidden(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    client = _client(runtime, "bob")

    response = _queue_ops(client, "org-a")

    assert response.status_code == 403
    assert response.json()["detail"] == "Organization access denied"


def test_the_message_limit_is_validated_and_respected(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_queue(runtime)
    client = _client(runtime, "alice")

    assert _queue_ops(client, "org-a", limit=0).status_code == 422
    assert _queue_ops(client, "org-a", limit=201).status_code == 422

    body = _queue_ops(client, "org-a", limit=2).json()
    assert body["message_count"] == 2
    assert body["summary"]["total"] == 4  # summary counts every message


def test_the_static_queue_route_wins_over_the_dynamic_workflow_route(
    tmp_path, monkeypatch
):
    """Registering the overview router before execution.py must keep /queue."""
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_queue(runtime)

    from api.endpoints import execution

    app = FastAPI()
    app.include_router(execution_overview.router)
    app.include_router(execution.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS["alice"]

    from fastapi.testclient import TestClient

    response = TestClient(app).get(
        "/api/v1/execution/queue", params={"organization_id": "org-a"}
    )

    assert response.status_code == 200
    assert response.json()["summary"]["total"] == 4


def test_queue_projection_filters_by_authoritative_workflow_id(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_queue(runtime)
    client = _client(runtime, "alice")

    response = _queue_ops(client, "org-a", workflow_id="wf-1")

    assert response.status_code == 200
    body = response.json()
    assert body["workflow_id"] == "wf-1"
    assert body["summary"] == {
        "pending": 1,
        "leased": 1,
        "completed": 0,
        "dead_letter": 0,
        "unknown": 0,
        "total": 2,
    }
    by_id = {row["message_id"]: row for row in body["messages"]}
    assert set(by_id) == {"m-pending", "m-expired"}
    assert by_id["m-pending"]["workflow_id"] == "wf-1"
    assert "m-foreign" not in by_id


def test_legacy_queue_messages_remain_unlinked_and_are_not_guessed(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_queue(runtime)
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a").json()
    by_id = {row["message_id"]: row for row in body["messages"]}

    assert by_id["m-dead"]["workflow_id"] is None
    filtered = _queue_ops(client, "org-a", workflow_id="wf-1").json()
    assert filtered["summary"]["total"] == 2


def test_governed_llm_calls_are_projected_without_value_or_token(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_llm_calls(runtime)
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a").json()

    by_key = {row["idempotency_key"]: row for row in body["llm_calls"]}
    assert set(by_key) == {"call-completed", "call-in-progress", "call-stale"}
    assert "call-foreign" not in by_key
    assert body["llm_call_count"] == 3
    assert by_key["call-completed"]["lease_state"] == "closed"
    assert by_key["call-in-progress"]["lease_state"] == "fresh"
    assert by_key["call-stale"]["lease_state"] == "stale"
    assert by_key["call-stale"]["failure_class"] == "provider_timeout"
    assert by_key["call-completed"]["failure_class"] is None
    assert by_key["call-completed"]["prompt_fingerprint"] == "f" * 64
    # Redaction: value, provenance and the fencing token are never exposed.
    assert all(
        key not in row
        for row in body["llm_calls"]
        for key in ("value", "provenance", "fencing_token")
    )
    assert body["llm_call_note"]
    assert "governed_llm_calls" in body["freshness"]["source"]


def test_governed_llm_calls_stay_org_keyed_without_a_workflow_column(
    tmp_path, monkeypatch
):
    """The projection is honest about its org-level grain.

    governed_llm_calls has no workflow column, so the projection carries no
    workflow field and a workflow filter does not change the LLM section.
    """
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_llm_calls(runtime)
    client = _client(runtime, "alice")

    body = _queue_ops(client, "org-a", workflow_id="wf-1").json()

    assert {row["idempotency_key"] for row in body["llm_calls"]} == {
        "call-completed", "call-in-progress", "call-stale"
    }
    assert all("workflow_id" not in row for row in body["llm_calls"])
    foreign = _client(runtime, "bob")
    assert {
        row["idempotency_key"] for row in _queue_ops(foreign, "org-b").json()["llm_calls"]
    } == {"call-foreign"}
