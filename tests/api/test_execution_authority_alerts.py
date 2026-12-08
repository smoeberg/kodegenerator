"""Authority grants/denials and derived threshold alerts are honest projections.

Issue #348 layer: authorization decisions are already persisted as immutable
domain events and effective grants as role assignments. This endpoint family
projects both without adding a source, and derives threshold alerts from
authoritative sources only — never guessing, never hiding a breach.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints import execution_overview
from domain.actor import Actor, ActorType
from domain.authorization_audit import create_authorization_audit_event
from domain.organization import Organization
from infrastructure.persistence.models import (
    OrganizationMembershipModel,
    RoleAssignmentModel,
    RoleDefinitionModel,
)
from infrastructure.persistence.repositories import EventStore
from infrastructure.runtime.queue import QueueMessageModel
from runtime.core import DORRuntime

USERS = {
    "alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "bob": User(username="bob", organization_id="org-b", full_name="bob"),
}


def _runtime(tmp_path, monkeypatch) -> DORRuntime:
    url = f"sqlite:///{tmp_path / 'authority.db'}"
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


class _Decision:
    """Minimal authorization decision matching the audit contract."""

    def __init__(
        self, allowed: bool, reason_code: str, organization_id: str = "org-a"
    ) -> None:
        self.allowed = allowed
        self.actor_id = "alice"
        self.organization_id = organization_id
        self.principal_id = "alice"
        self.capability_id = "pipeline.start"
        self.resource_id = "resource-1"
        self.resource_organization_id = organization_id
        self.reason_code = reason_code
        self.reason = "denied by policy" if not allowed else "granted by role"
        self.fingerprint = "fp-1"


def _seed_authorization_events(runtime: DORRuntime) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        store = EventStore(session)
        store.append(
            create_authorization_audit_event(
                _Decision(True, "granted_by_role"),
                command_id="cmd-1",
                command_type="pipeline_started",
                allowed=True,
            )
        )
        store.append(
            create_authorization_audit_event(
                _Decision(False, "missing_capability"),
                command_id="cmd-2",
                command_type="gate_approved",
                allowed=False,
            )
        )
        stale = create_authorization_audit_event(
            _Decision(False, "missing_capability"),
            command_id="cmd-old",
            command_type="gate_approved",
            allowed=False,
        )
        stale.timestamp = now - timedelta(hours=48)
        store.append(stale)
        session.commit()
    with runtime.database.session("org-b") as session:
        EventStore(session).append(
            create_authorization_audit_event(
                _Decision(False, "missing_capability", organization_id="org-b"),
                command_id="cmd-foreign",
                command_type="gate_approved",
                allowed=False,
            )
        )
        session.commit()


def _seed_grants(runtime: DORRuntime) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            RoleDefinitionModel(
                id="role-pm",
                organization_id="org-a",
                name="Product manager",
                capabilities=["pipeline.start", "gate.approve"],
                status="active",
            )
        )
        session.add(
            RoleDefinitionModel(
                id="role-retired",
                organization_id="org-a",
                name="Retired role",
                capabilities=["legacy"],
                status="inactive",
            )
        )
        session.flush()
        session.add(
            RoleAssignmentModel(
                actor_id="alice",
                organization_id="org-a",
                role_definition_id="role-pm",
                status="active",
                created_at=now,
            )
        )
        session.add(
            RoleAssignmentModel(
                actor_id="alice",
                organization_id="org-a",
                role_definition_id="role-retired",
                status="active",
                created_at=now,
            )
        )
        session.commit()


def _seed_queue(runtime: DORRuntime, **statuses: str) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        for index, (name, status) in enumerate(statuses.items()):
            session.add(
                QueueMessageModel(
                    organization_id="org-a",
                    id=f"m-{name}",
                    topic="factory.work",
                    payload={"work_package_id": name},
                    status=status,
                    attempts=0,
                    available_at=now,
                    lease_until=(
                        now - timedelta(minutes=5)
                        if status == "leased-expired"
                        else now + timedelta(minutes=5)
                    ),
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()


def _client(runtime: DORRuntime, username: str) -> TestClient:
    app = FastAPI()
    app.include_router(execution_overview.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS[username]
    return TestClient(app)


def _authority(client: TestClient, organization_id: str, **params):
    query = {"organization_id": organization_id, **params}
    return client.get("/api/v1/execution/authority", params=query)


def test_authority_projects_decisions_and_effective_grants(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_authorization_events(runtime)
    _seed_grants(runtime)
    client = _client(runtime, "alice")

    body = _authority(client, "org-a").json()

    assert body["summary"] == {"granted": 1, "denied": 2}
    decisions = body["decisions"]
    assert [row["decision"] for row in decisions] == [
        "denied", "granted", "denied",
    ]
    denied = decisions[0]
    assert denied["capability_id"] == "pipeline.start"
    assert denied["reason_code"] == "missing_capability"
    assert denied["command_type"] == "gate_approved"
    assert denied["correlation_id"] == "cmd-2"
    assert all("metadata" not in row for row in decisions)

    grants = {row["role_definition_id"]: row for row in body["grants"]}
    # The inactive role definition must never appear as an effective grant.
    assert set(grants) == {"role-pm"}
    assert grants["role-pm"]["capabilities"] == ["pipeline.start", "gate.approve"]


def test_authority_includes_the_inactive_role_definition_only_via_status(
    tmp_path, monkeypatch
):
    """Grants join active definitions; the inactive definition is excluded."""
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_grants(runtime)
    client = _client(runtime, "alice")

    body = _authority(client, "org-a").json()

    assert {row["role_definition_id"] for row in body["grants"]} == {"role-pm"}


def test_authority_decision_filter_is_validated_and_respected(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_authorization_events(runtime)
    client = _client(runtime, "alice")

    assert _authority(client, "org-a", decision="sometimes").status_code == 422

    denied = _authority(client, "org-a", decision="denied").json()
    assert [row["decision"] for row in denied["decisions"]] == ["denied", "denied"]
    granted = _authority(client, "org-a", decision="granted").json()
    assert [row["decision"] for row in granted["decisions"]] == ["granted"]


def test_authority_is_tenant_scoped(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_authorization_events(runtime)
    client = _client(runtime, "alice")

    body = _authority(client, "org-a").json()

    assert all(row["command_id"] != "cmd-foreign" for row in body["decisions"])
    assert _authority(client, "org-a").json()["summary"]["denied"] == 2

    foreign = _client(runtime, "bob")
    response = _authority(foreign, "org-a")
    assert response.status_code == 403


def test_alerts_breach_thresholds_from_authoritative_sources(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_authorization_events(runtime)
    _seed_queue(runtime, dead="dead_letter", live="leased")
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    components = {alert["component"] for alert in body["alerts"]}
    assert "queue" in components
    dead_letter = next(
        alert
        for alert in body["alerts"]
        if alert["detail"] == "dead-letter messages require operator attention"
    )
    assert dead_letter["severity"] == "critical"
    assert dead_letter["observed"] == 1
    assert body["thresholds"]["dead_letter_messages"] == 0
    assert body["thresholds"]["denied_authorizations_24h"] == 5
    # Only one denial is recent; the 48h-old one must not be counted.
    assert not any(
        alert["component"] == "authority" for alert in body["alerts"]
    )
    assert body["freshness"]["fetched_at"]


def test_alerts_stay_silent_below_thresholds(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    assert body["alerts"] == []
    assert body["alert_count"] == 0


def test_alerts_flag_repeated_authorization_denials(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    with runtime.database.session("org-a") as session:
        store = EventStore(session)
        for index in range(5):
            store.append(
                create_authorization_audit_event(
                    _Decision(False, "missing_capability"),
                    command_id=f"cmd-{index}",
                    command_type="gate_approved",
                    allowed=False,
                )
            )
        session.commit()
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    authority_alerts = [
        alert for alert in body["alerts"] if alert["component"] == "authority"
    ]
    assert len(authority_alerts) == 1
    assert authority_alerts[0]["observed"] == 5
    assert authority_alerts[0]["severity"] == "warning"


def test_alerts_are_tenant_scoped(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-b") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-b",
                id="m-dead",
                topic="factory.work",
                payload={},
                status="dead_letter",
                attempts=5,
                available_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    assert body["alerts"] == []

    foreign = _client(runtime, "bob")
    response = foreign.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    )
    assert response.status_code == 403
