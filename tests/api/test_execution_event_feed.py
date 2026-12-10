"""The global event feed is authorized, tenant-scoped and replayable.

Issue #348 layer: the persisted event store (`domain_events`) backs an
authorized feed with reconnect/replay semantics via a (timestamp, id) keyset
cursor. Events are projected without metadata payloads, and a cross-tenant
caller never sees another organization's events.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints import execution, execution_overview
from domain.actor import Actor, ActorType
from domain.event import Event, EventType
from domain.organization import Organization
from infrastructure.persistence.repositories import EventStore
from runtime.core import DORRuntime

USERS = {
    "alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "bob": User(username="bob", organization_id="org-b", full_name="bob"),
}


def _runtime(tmp_path, monkeypatch) -> DORRuntime:
    database_url = f"sqlite:///{tmp_path / 'event-feed.db'}"
    monkeypatch.setenv("DOR_ENV", "development")
    runtime = DORRuntime(database_url)
    runtime.boot()
    for organization_id, username in (("org-a", "alice"), ("org-b", "bob")):
        runtime.create_organization(
            Organization(id=organization_id, name=organization_id)
        )
        runtime.register_actor(
            Actor(id=username, type=ActorType.HUMAN, identity=username),
            organization_id=organization_id,
        )
    return runtime


def _seed_events(runtime: DORRuntime, workflow_id: str, count: int = 3) -> datetime:
    base = datetime.now(timezone.utc) - timedelta(minutes=10)
    with runtime.database.session("org-a") as session:
        store = EventStore(session)
        for index in range(count):
            store.append(
                Event(
                    event_type=EventType.WORKFLOW_STATE_CHANGED,
                    aggregate_id=workflow_id,
                    aggregate_type="workflow",
                    organization_id="org-a",
                    actor_id="alice",
                    correlation_id="corr-1",
                    causation_id=f"cause-{index}",
                    timestamp=base + timedelta(seconds=index),
                    metadata={"payload": f"secret-{index}"},
                )
            )
        session.commit()
    return base


def _seed_foreign_event(runtime: DORRuntime, workflow_id: str) -> None:
    with runtime.database.session("org-b") as session:
        EventStore(session).append(
            Event(
                event_type=EventType.WORKFLOW_STATE_CHANGED,
                aggregate_id=workflow_id,
                aggregate_type="workflow",
                organization_id="org-b",
                actor_id="bob",
                correlation_id="corr-foreign",
                causation_id="cause-foreign",
                metadata={"payload": "foreign-secret"},
            )
        )
        session.commit()


def _client(runtime: DORRuntime, username: str) -> TestClient:
    app = FastAPI()
    app.include_router(execution_overview.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS[username]
    return TestClient(app)


def _feed(client: TestClient, organization_id: str, **params):
    query = {"organization_id": organization_id, **params}
    return client.get("/api/v1/execution/feed", params=query)


def test_the_feed_is_tenant_scoped_and_redacted(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1")
    _seed_foreign_event(runtime, "wf-1")
    client = _client(runtime, "alice")

    response = _feed(client, "org-a")

    assert response.status_code == 200
    body = response.json()
    assert body["event_count"] == 3
    assert body["has_more"] is False
    events = body["events"]
    assert [event["causation_id"] for event in events] == [
        "cause-0", "cause-1", "cause-2",
    ]
    timestamps = [event["timestamp"] for event in events]
    assert timestamps == sorted(timestamps)
    assert all("metadata" not in event for event in events)
    assert "secret-0" not in str(body)
    assert "foreign-secret" not in str(body)
    assert body["cursor"]["id"] == events[-1]["event_id"]
    assert body["freshness"]["source"] == "domain_events"


def test_the_feed_replays_from_the_returned_cursor(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1", count=5)
    client = _client(runtime, "alice")

    first = _feed(client, "org-a", limit=2).json()
    assert first["event_count"] == 2
    assert first["has_more"] is True

    cursor = first["cursor"]
    resumed = _feed(
        client,
        "org-a",
        limit=2,
        after_timestamp=cursor["timestamp"],
        after_id=cursor["id"],
    ).json()

    assert resumed["event_count"] == 2
    first_page_ids = {event["event_id"] for event in first["events"]}
    second_page_ids = {event["event_id"] for event in resumed["events"]}
    assert first_page_ids.isdisjoint(second_page_ids)

    tail_cursor = resumed["cursor"]
    tail = _feed(
        client,
        "org-a",
        after_timestamp=tail_cursor["timestamp"],
        after_id=tail_cursor["id"],
    ).json()
    assert tail["event_count"] == 1
    assert tail["has_more"] is False
    all_ids = first_page_ids | second_page_ids | {
        event["event_id"] for event in tail["events"]
    }
    assert len(all_ids) == 5


def test_a_torn_cursor_is_rejected(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    assert _feed(client, "org-a", after_timestamp="2026-12-08T09:00:00+00:00").status_code == 422
    assert _feed(client, "org-a", after_id="evt-1").status_code == 422


def test_a_non_member_of_the_organization_is_forbidden(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    client = _client(runtime, "bob")

    response = _feed(client, "org-a")

    assert response.status_code == 403
    assert response.json()["detail"] == "Organization access denied"


def test_the_limit_is_validated(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    assert _feed(client, "org-a", limit=0).status_code == 422
    assert _feed(client, "org-a", limit=501).status_code == 422


def test_the_feed_route_wins_over_the_dynamic_workflow_route(
    tmp_path, monkeypatch
):
    """Registering the overview router before execution.py must keep /feed."""
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1")

    app = FastAPI()
    app.include_router(execution_overview.router)
    app.include_router(execution.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS["alice"]

    response = TestClient(app).get(
        "/api/v1/execution/feed", params={"organization_id": "org-a"}
    )

    assert response.status_code == 200
    assert response.json()["event_count"] == 3


def _seed_denied_event(runtime: DORRuntime, workflow_id: str) -> None:
    with runtime.database.session("org-a") as session:
        EventStore(session).append(
            Event(
                event_type=EventType.AUTHORIZATION_DENIED,
                aggregate_id=workflow_id,
                aggregate_type="workflow",
                organization_id="org-a",
                actor_id="mallory",
                correlation_id="corr-denied",
                causation_id="cause-denied",
                metadata={"payload": "denied-secret"},
            )
        )
        session.commit()


def test_audit_filters_narrow_the_persisted_rows(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1")
    _seed_denied_event(runtime, "wf-1")
    client = _client(runtime, "alice")

    body = _feed(client, "org-a", event_type="AUTHORIZATION_DENIED").json()

    assert body["event_count"] == 1
    assert body["events"][0]["event_type"] == "AUTHORIZATION_DENIED"
    assert body["events"][0]["actor_id"] == "mallory"
    assert body["filters"]["event_type"] == "AUTHORIZATION_DENIED"

    body = _feed(client, "org-a", actor_id="alice").json()

    assert body["event_count"] == 3
    assert body["filters"]["actor_id"] == "alice"

    body = _feed(client, "org-a", aggregate_id="wf-1").json()

    assert body["event_count"] == 4


def test_audit_time_window_filters_the_feed(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    base = _seed_events(runtime, "wf-1")
    client = _client(runtime, "alice")

    boundary = (base + timedelta(milliseconds=500)).isoformat()
    body = _feed(client, "org-a", since=boundary).json()

    assert body["event_count"] == 2
    assert body["filters"]["since"] == boundary

    body = _feed(client, "org-a", until=boundary).json()

    assert body["event_count"] == 1
    assert body["filters"]["until"] == boundary


def test_unknown_event_type_is_rejected_fail_closed(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1")
    client = _client(runtime, "alice")

    response = _feed(client, "org-a", event_type="NOT_A_REAL_TYPE")

    assert response.status_code == 422


def test_inverted_time_window_is_rejected_fail_closed(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_events(runtime, "wf-1")
    client = _client(runtime, "alice")

    base = datetime.now(timezone.utc)
    response = _feed(
        client,
        "org-a",
        since=base.isoformat(),
        until=(base - timedelta(minutes=1)).isoformat(),
    )

    assert response.status_code == 422
