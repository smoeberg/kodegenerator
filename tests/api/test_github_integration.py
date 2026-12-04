"""The GitHub integration API (GAP-44): store, status and bounded test."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints import integrations
from domain.actor import Actor, ActorType
from domain.organization import Organization
from infrastructure.persistence.models import OrganizationMembershipModel
from runtime.core import DORRuntime
from services.secrets import SecretsService

TOKEN = "ghp_" + "b" * 36
PATH = "/api/v1/integrations/github/config"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DOR_ENCRYPTION_KEY", "test-root-" + "k" * 40)
    # The runner may export a GitHub token; the compatibility path must not
    # make an unstored integration look configured.
    for name in ("DOR_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    runtime = DORRuntime(f"sqlite:///{tmp_path / 'dor.db'}")
    runtime.boot()
    runtime.create_organization(Organization(id="org-a", name="org-a"))
    now = datetime.now(timezone.utc)
    for user in ("alice", "carol"):
        runtime.register_actor(
            Actor(id=user, type=ActorType.HUMAN, identity=user), organization_id="org-a"
        )
    with runtime.database.session() as session:
        for user, admin in (("alice", True), ("carol", False)):
            session.add(
                OrganizationMembershipModel(
                    username=user,
                    organization_id="org-a",
                    is_admin=admin,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()
    app = FastAPI()
    app.include_router(integrations.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    current = {"user": "alice"}
    app.dependency_overrides[get_current_active_user] = lambda: User(
        username=current["user"], organization_id="org-a", full_name=current["user"]
    )
    return TestClient(app), runtime, current


def test_an_admin_stores_the_github_token_encrypted_and_never_sees_it_again(api) -> None:
    client, runtime, current = api
    body = {
        "organization_id": "org-a",
        "url": "http://github.example/",
        "owner": "fabrik",
        "token": TOKEN,
    }

    current["user"] = "carol"
    assert client.put(PATH, json=body).status_code == 403
    current["user"] = "alice"
    saved = client.put(PATH, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["token_configured"] and saved.json()["owner"] == "fabrik"
    assert TOKEN not in saved.text

    # A config change without a new token keeps the stored one.
    kept = client.put(PATH, json={**body, "owner": "andet", "token": None})
    assert kept.json()["token_configured"] and kept.json()["owner"] == "andet"
    assert SecretsService(runtime.database).resolve("org-a", "github").token == TOKEN

    current["user"] = "carol"
    read = client.get(PATH, params={"organization_id": "org-a"})
    assert read.status_code == 200 and TOKEN not in read.text

    bad = client.put(PATH, json={**body, "url": "http://dor:secret@github.example"})
    assert bad.status_code in {403, 422}


def test_the_github_test_endpoint_signs_in_with_the_stored_token(api, monkeypatch) -> None:
    client, runtime, _ = api
    client.put(
        PATH,
        json={
            "organization_id": "org-a",
            "url": "http://github.example",
            "owner": "fabrik",
            "token": TOKEN,
        },
    )

    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers))

        class R:
            status_code = 200

            @staticmethod
            def json():
                return {"login": "fabrik-bot"}

        return R()

    monkeypatch.setattr(requests, "get", fake_get)
    result = client.post(
        "/api/v1/integrations/github/test", params={"organization_id": "org-a"}
    ).json()
    assert result["verified"] and result["user"] == "fabrik-bot"
    # The token travels only as a header to the API base, never in a URL.
    (url, headers), = calls
    assert url == "http://github.example/user"
    assert headers["Authorization"] == f"Bearer {TOKEN}"


def test_the_github_test_endpoint_reports_an_unreadable_token_without_it(api) -> None:
    client, _, _ = api
    result = client.post(
        "/api/v1/integrations/github/test", params={"organization_id": "org-a"}
    ).json()
    assert result["configured"] is False and result["verified"] is False
    assert TOKEN not in str(result)
