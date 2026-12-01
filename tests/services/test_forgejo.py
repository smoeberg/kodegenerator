"""Forgejo stores the factory's code; DOR decides (decision 44).

The push runs real git against a local bare repository standing in for
Forgejo; the Forgejo API is a fake session.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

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
from services import forgejo

TOKEN = "forgejo-token-" + "t" * 30


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    git(repo, "commit", "-q", "--allow-empty", "-m", "start")
    remote = tmp_path / "forgejo.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    return repo, remote


def test_main_the_milestone_branch_and_known_good_tags_are_pushed(project) -> None:
    repo, remote = project
    git(repo, "branch", "milestone/m1")
    git(repo, "branch", "scratch")  # the factory's own work refs stay home
    result = forgejo.push(repo, str(remote))
    assert result["ok"], result
    assert set(result["refs"]) == {"refs/heads/main", "refs/heads/milestone/m1"}
    assert git(remote, "branch", "--list") .split() == ["main", "milestone/m1"]

    git(repo, "tag", "known-good/m1")
    git(repo, "branch", "-D", "milestone/m1")
    result = forgejo.push(repo, str(remote))
    assert result["ok"], result
    assert git(remote, "branch", "--list").split() == ["main"]  # pruned
    assert git(remote, "tag", "--list") == "known-good/m1"


def test_a_rebased_milestone_branch_is_replaced_but_main_never_is(project) -> None:
    repo, remote = project
    git(repo, "checkout", "-q", "-b", "milestone/m1")
    git(repo, "commit", "-q", "--allow-empty", "-m", "day 1")
    assert forgejo.push(repo, str(remote))["ok"]
    git(repo, "reset", "-q", "--hard", "HEAD~1")  # the day was discarded
    git(repo, "commit", "-q", "--allow-empty", "-m", "day 1 again")
    assert forgejo.push(repo, str(remote))["ok"]
    assert git(remote, "rev-parse", "milestone/m1") == git(repo, "rev-parse", "HEAD")

    # Someone committed to main in Forgejo by hand: DOR refuses to overwrite it.
    clone = repo.parent / "clone"
    git(repo.parent, "clone", "-q", "-b", "main", str(remote), str(clone))
    git(clone, "config", "user.name", "x")
    git(clone, "config", "user.email", "x@x")
    git(clone, "commit", "-q", "--allow-empty", "-m", "by hand")
    git(clone, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "merged milestone")
    result = forgejo.push(repo, str(remote))
    assert not result["ok"]
    assert result["rejected"] == ["refs/heads/main"]


def test_the_token_never_appears_in_arguments_or_output(project, monkeypatch) -> None:
    repo, _ = project
    seen = {}
    real = subprocess.run

    def spy(args, **kwargs):
        seen["args"] = args
        return real(args, **kwargs)

    monkeypatch.setattr(forgejo.subprocess, "run", spy)
    auth = forgejo._auth_environment("dor", TOKEN)
    result = forgejo.push(
        repo, "http://127.0.0.1:9/fabrik/p.git", auth=auth, secrets=(TOKEN,)
    )
    assert not result["ok"]
    assert TOKEN not in " ".join(seen["args"])
    assert TOKEN not in result["detail"]
    assert all(TOKEN not in v for v in auth.values())  # base64 only, in the env


class Response:
    def __init__(self, status: int, body=None) -> None:
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class FakeForgejo:
    def __init__(self, *, user="dor", orgs=("fabrik",), repos=(), token=TOKEN):
        self.user, self.orgs, self.repos, self.token = user, set(orgs), set(repos), token
        self.created = []

    def _authorized(self, headers) -> bool:
        return headers.get("Authorization") == f"token {self.token}"

    def get(self, url, headers=None, timeout=None):
        if not self._authorized(headers or {}):
            return Response(401)
        path = url.split("/api/v1/", 1)[1]
        if path == "user":
            return Response(200, {"login": self.user})
        if path.startswith("orgs/"):
            return Response(200 if path[5:] in self.orgs else 404)
        if path.startswith("repos/"):
            return Response(200 if path[6:] in self.repos else 404)
        return Response(404)

    def post(self, url, headers=None, json=None, timeout=None):
        assert self._authorized(headers or {})
        path = url.split("/api/v1/", 1)[1]
        owner = self.user if path == "user/repos" else path.split("/")[1]
        self.created.append((owner, json))
        self.repos.add(f"{owner}/{json['name']}")
        return Response(201)


def test_check_reports_bounded_status() -> None:
    url = "http://forgejo:3000"
    assert forgejo.check(url, "fabrik", "", session=FakeForgejo())["error"] == "not_configured"
    assert (
        forgejo.check(url, "fabrik", "wrong", session=FakeForgejo())["error"]
        == "authentication_failed"
    )
    assert (
        forgejo.check(url, "nobody", TOKEN, session=FakeForgejo())["error"]
        == "owner_not_found"
    )
    ok = forgejo.check(url, "fabrik", TOKEN, session=FakeForgejo())
    assert ok["verified"] and ok["owner_kind"] == "org" and TOKEN not in str(ok)
    assert forgejo.check(url, "DOR", TOKEN, session=FakeForgejo())["owner_kind"] == "user"

    class Down:
        def get(self, *a, **k):
            raise requests.ConnectionError("refused")

    assert forgejo.check(url, "fabrik", TOKEN, session=Down())["error"] == "connection_error"


def test_the_repository_is_created_private_once() -> None:
    fake = FakeForgejo()
    url = "http://forgejo:3000"
    first = forgejo.ensure_repository(url, "fabrik", TOKEN, "husregel-register", session=fake)
    again = forgejo.ensure_repository(url, "fabrik", TOKEN, "husregel-register", session=fake)
    assert first["created"] and not again["created"]
    assert len(fake.created) == 1
    owner, body = fake.created[0]
    assert owner == "fabrik" and body["private"] and not body["auto_init"]


def test_urls_with_credentials_are_refused() -> None:
    assert forgejo.clean_url("http://forgejo:3000/") == "http://forgejo:3000"
    for bad in ("ftp://x", "http://u:p@forgejo", "forgejo:3000", "http://x/?a=1"):
        with pytest.raises(ValueError):
            forgejo.clean_url(bad)
    assert forgejo.repository_name("husregel register/v1") == "husregel-register-v1"


# ------------------------------------------------------------------ API


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DOR_ENCRYPTION_KEY", "test-root-" + "k" * 40)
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


def test_an_admin_stores_the_token_encrypted_and_never_sees_it_again(api) -> None:
    client, runtime, current = api
    path = "/api/v1/integrations/forgejo/config"
    body = {"organization_id": "org-a", "url": "http://forgejo:3000/", "owner": "fabrik", "token": TOKEN}

    current["user"] = "carol"
    assert client.put(path, json=body).status_code == 403
    current["user"] = "alice"
    saved = client.put(path, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["token_configured"] and saved.json()["url"] == "http://forgejo:3000"
    assert TOKEN not in saved.text

    # Changing the owner keeps the stored token.
    kept = client.put(path, json={**body, "owner": "andet", "token": None})
    assert kept.json()["token_configured"] and kept.json()["owner"] == "andet"
    assert forgejo.load(runtime.database, "org-a")["token"] == TOKEN

    current["user"] = "carol"
    read = client.get(path, params={"organization_id": "org-a"})
    assert read.status_code == 200 and TOKEN not in read.text
    assert client.post("/api/v1/integrations/forgejo/test", params={"organization_id": "org-a"}).status_code == 403

    bad = client.put(path, json={**body, "url": "http://dor:secret@forgejo"})
    assert bad.status_code in {403, 422}


def test_mirror_does_nothing_until_forgejo_is_set_up(api, project) -> None:
    _, runtime, _ = api
    repo, _ = project
    assert forgejo.mirror(runtime.database, "org-a", repo, "p") is None
