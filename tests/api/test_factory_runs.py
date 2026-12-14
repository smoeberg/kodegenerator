"""Factory runs: the worker writes the run, organization members read it.

Runs against a real (SQLite) DOR database migrated to head, so migration 037
is exercised too, and drives the worker side through ``FactoryApi`` against
the mounted router.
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
from execution.factory_events import ApiSink, record
from execution.milestone import MilestoneError
from infrastructure.persistence.factory_run_store import (
    FactoryRunError,
    FactoryRunNotFound,
    FactoryRunStore,
)
from infrastructure.persistence.models import OrganizationMembershipModel
from infrastructure.runtime.db import build_session_factory
from runtime.core import DORRuntime
from services.agent_log_store import AgentLogError
from services.factory_api_client import (
    ApiAgentLogStore,
    ApiMilestoneStore,
    FactoryApi,
    FactoryApiError,
)
from services.worker_identity import WorkerIdentityStore

CREDENTIAL = "w" * 48
USERS = {
    "token-alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "token-bob": User(username="bob", organization_id="org-b", full_name="bob"),
    "token-carol": User(username="carol", organization_id="org-a", full_name="carol"),
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DOR_JWT_SECRET_KEY", "factory-runs-test-secret-0123456789")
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
    from api.dependencies import get_requirement_version_store
    from infrastructure.persistence.requirement_version_store import RequirementVersionStore

    app.dependency_overrides[get_requirement_version_store] = lambda: RequirementVersionStore(sessions)
    from api.dependencies import get_change_request_store
    from infrastructure.persistence.change_request_store import ChangeRequestStore

    app.dependency_overrides[get_change_request_store] = lambda: ChangeRequestStore(sessions)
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


def worker(client, org="org-a", service="factory-athos") -> FactoryApi:
    return FactoryApi(
        "http://testserver",
        org,
        service_id=service,
        credential=CREDENTIAL,
        instance_id="athos",
        session=client,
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


def test_an_admin_registers_the_worker_and_only_an_admin_may(setup) -> None:
    client, _ = setup
    assert register(client, token="token-carol").status_code == 403  # not admin
    assert register(client, token="token-bob").status_code == 403  # other org
    assert register(client).status_code == 201
    # Same identity, another credential: refused, never replaced.
    again = client.post(
        f"{base()}/workers",
        json={"service_id": "factory-athos", "credential": "x" * 48},
        headers={"Authorization": "Bearer token-alice"},
    )
    assert again.status_code == 409


def test_the_worker_signs_in_and_records_the_run_members_read_it(setup) -> None:
    client, _ = setup
    register(client)
    api = worker(client)
    store = ApiMilestoneStore(api)
    created = store.create({"milestone_id": "M1", "status": "running", "packages": {}})
    assert (created["revision"], created["organization_id"]) == (1, "org-a")
    updated = store.put({**created, "status": "awaiting_approval"})
    assert updated["revision"] == 2
    with pytest.raises(MilestoneError, match="concurrently"):
        store.put(created)  # stale revision
    with pytest.raises(MilestoneError, match="already exists"):
        store.create({"milestone_id": "M1", "status": "running"})
    with pytest.raises(MilestoneError, match="no milestone"):
        store.get("M2")

    api.send_events(
        [
            record("sprint_started", "Sprint 1", milestone_id="M1", sprint=1),
            record(
                "coder_finished",
                "done",
                level="warning",
                milestone_id="M1",
                sprint=1,
                package="module-a",
                role="coder",
                seconds=3.2,
            ),
        ]
    )
    reader = {"Authorization": "Bearer token-carol"}
    listing = client.get(f"{base()}/milestones", headers=reader).json()
    assert [m["milestone_id"] for m in listing["milestones"]] == ["M1"]
    state = client.get(f"{base()}/milestones/M1", headers=reader).json()
    assert state["status"] == "awaiting_approval"
    events = client.get(f"{base()}/milestones/M1/events", headers=reader).json()
    assert [e["kind"] for e in events["events"]] == ["sprint_started", "coder_finished"]
    assert events["events"][1]["data"] == {"seconds": 3.2}
    assert events["events"][1]["source"] == "factory-athos@athos"
    later = client.get(
        f"{base()}/milestones/M1/events",
        params={"after_id": events["events"][0]["event_id"], "level": "warning"},
        headers=reader,
    ).json()
    assert [e["package"] for e in later["events"]] == ["module-a"]

    logs = ApiAgentLogStore(api)
    reference = logs.put({"prompt": "build it", "stream": ["a"]})
    assert logs.get(reference) == {"prompt": "build it", "stream": ["a"]}
    shown = client.get(
        f"{base()}/agent-logs/{reference.split(':')[1]}", headers=reader
    ).json()
    assert shown["prompt"] == "build it"
    with pytest.raises(AgentLogError):
        logs.get("sha256:" + "0" * 64)


def test_execution_receipts_are_immutable_authenticated_and_tenant_scoped(setup) -> None:
    import hashlib

    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    manifest = {
        "schema_version": 1,
        "receipt_id": "receipt-001",
        "execution_id": "execution-001",
        "milestone_id": "M1",
        "requested_actor_id": "alice",
        "stage": "sprint_integrated",
        "candidate": {
            "commit_sha": "a" * 40,
            "tree_sha": "b" * 40,
            "commit_sha_after": "a" * 40,
            "tree_sha_after": "b" * 40,
            "working_tree_sha256_before": "c" * 64,
            "working_tree_sha256_after": "c" * 64,
            "unchanged": True,
        },
        "runner": {"id": "dor-milestone-suite/1", "sandbox": "bubblewrap-process"},
        "command": ["python", "-m", "pytest"],
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": "2026-12-01T10:01:00+00:00",
        "timeout_seconds": 3600,
        "status": "passed",
        "exit_code": 0,
        "output_sha256": hashlib.sha256(b"passed").hexdigest(),
        "output_bytes": 6,
        "ignored": [],
    }
    saved = api.record_execution_receipt(manifest)
    assert saved["recorded_by"] == "factory-athos@athos"
    assert saved["manifest"] == manifest
    assert len(saved["manifest_sha256"]) == 64

    # A retry of the same execution and exact manifest is idempotent.
    retried = api.record_execution_receipt(manifest)
    assert retried["manifest_sha256"] == saved["manifest_sha256"]

    # Reusing an execution ID to rewrite history is rejected.
    changed = {**manifest, "status": "failed", "exit_code": 1}
    with pytest.raises(FactoryApiError, match="409"):
        api.record_execution_receipt(changed)

    member = {"Authorization": "Bearer token-carol"}
    listed = client.get(
        f"{base()}/milestones/M1/execution-receipts", headers=member
    )
    assert listed.status_code == 200
    assert [r["receipt_id"] for r in listed.json()["receipts"]] == ["receipt-001"]

    # A real receipt in org-b must remain invisible to org-a.
    register(client, org="org-b", token="token-bob", service="factory-bob")
    other_api = worker(client, org="org-b", service="factory-bob")
    ApiMilestoneStore(other_api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    other_manifest = {
        **manifest,
        "receipt_id": "receipt-org-b",
        "execution_id": "execution-org-b",
        "milestone_id": "M1",
    }
    other_api.record_execution_receipt(other_manifest)
    stranger = {"Authorization": "Bearer token-bob"}
    assert client.get(
        f"{base('org-b')}/milestones/M1/execution-receipts", headers=stranger
    ).json()["receipts"][0]["receipt_id"] == "receipt-org-b"
    denied = client.get(
        f"{base('org-b')}/milestones/M1/execution-receipts",
        headers={"Authorization": "Bearer token-alice"},
    )
    assert denied.status_code == 403

    # An organization member cannot forge a receipt.
    forbidden = client.post(
        f"{base()}/execution-receipts",
        json=manifest,
        headers=member,
    )
    assert forbidden.status_code == 403


def test_members_cannot_write_and_strangers_cannot_read(setup) -> None:
    client, _ = setup
    register(client)
    ApiMilestoneStore(worker(client)).create(
        {"milestone_id": "M1", "status": "running"}
    )
    member = {"Authorization": "Bearer token-alice"}
    assert (
        client.post(
            f"{base()}/milestones", json={"milestone_id": "M9"}, headers=member
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{base()}/events",
            json={"events": [{"milestone_id": "M1", "kind": "x", "message": "m"}]},
            headers=member,
        ).status_code
        == 403
    )
    stranger = {"Authorization": "Bearer token-bob"}
    assert client.get(f"{base()}/milestones/M1", headers=stranger).status_code == 403
    assert client.get(f"{base()}/milestones").status_code == 401


def test_a_worker_token_is_bound_to_its_organization(setup) -> None:
    client, _ = setup
    register(client)
    api = worker(client)
    api.call("GET", "/milestones")
    token = api._token
    # The same token against another organization is refused.
    response = client.get(
        f"{base('org-b')}/milestones", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403
    # A wrong credential gets no token.
    with pytest.raises(FactoryApiError, match="sign-in failed"):
        FactoryApi(
            "http://testserver",
            "org-a",
            service_id="factory-athos",
            credential="z" * 48,
            session=client,
        ).call("GET", "/milestones")


def test_a_disabled_worker_loses_access_with_its_next_request(setup) -> None:
    client, sessions = setup
    register(client)
    api = worker(client)
    api.call("GET", "/milestones")
    from infrastructure.persistence.database import apply_tenant_context
    from infrastructure.persistence.worker_identity_models import (
        WorkerServiceIdentityModel,
    )

    with sessions() as session, session.begin():
        apply_tenant_context(session, "org-a")
        session.get(
            WorkerServiceIdentityModel, ("org-a", "factory-athos")
        ).disabled = True
    with pytest.raises(FactoryApiError):
        api.call("GET", "/milestones")


def test_unsent_events_are_kept_and_sent_with_the_next(setup) -> None:
    sent: list[list[dict]] = []
    failing = {"on": True}

    def send(batch):
        if failing["on"]:
            raise FactoryApiError("down", 503)
        sent.append(list(batch))

    sink = ApiSink(send)
    with pytest.raises(FactoryApiError):
        sink.write(record("a", "first", milestone_id="M1"))
    failing["on"] = False
    sink.write(record("b", "second", milestone_id="M1"))
    assert [e["kind"] for e in sent[0]] == ["a", "b"]


def test_store_refuses_bad_digests_and_cross_organization_reads(setup) -> None:
    _, sessions = setup
    store = FactoryRunStore(sessions)
    from infrastructure.persistence.factory_run_store import (
        FactoryRunError,
        FactoryRunNotFound,
    )

    with pytest.raises(FactoryRunError, match="does not match"):
        store.put_agent_log("org-a", "0" * 64, '{"x":1}')
    store.create_milestone("org-a", {"milestone_id": "M1", "status": "running"})
    with pytest.raises(FactoryRunNotFound):
        store.get_milestone("org-b", "M1")
    with pytest.raises(FactoryRunError, match="cannot change organization"):
        store.create_milestone(
            "org-b", {"milestone_id": "M2", "organization_id": "org-a"}
        )


def test_the_backend_is_dor_when_registered_and_files_otherwise(
    tmp_path, monkeypatch
) -> None:
    from execution.factory_backend import factory_backend

    for name in (
        "DOR_API_URL",
        "DOR_FACTORY_WORKER_ID",
        "DOR_FACTORY_WORKER_CREDENTIAL",
        "DOR_RUNTIME_ROLE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DOR_MILESTONE_DIR", str(tmp_path / "m"))
    monkeypatch.setenv("DOR_AGENT_LOG_DIR", str(tmp_path / "l"))
    monkeypatch.setenv("DOR_RUN_LOG_DIR", str(tmp_path / "r"))
    files = factory_backend("org-a", echo=False)
    assert files.kind == "files"
    files.events.emit("x", "hello", milestone_id="M1")
    assert (tmp_path / "r" / "org-a" / "M1.jsonl").is_file()
    with pytest.raises(RuntimeError, match="not registered"):
        factory_backend("org-a", require_dor=True)

    monkeypatch.setenv("DOR_API_URL", "http://localhost:8000")
    monkeypatch.setenv("DOR_FACTORY_WORKER_ID", "factory-athos")
    monkeypatch.setenv("DOR_FACTORY_WORKER_CREDENTIAL", CREDENTIAL)
    dor = factory_backend("org-a", echo=False)
    assert dor.kind == "dor" and isinstance(dor.milestones, ApiMilestoneStore)
    assert callable(dor.receipt_recorder)


# --------------------------------------------------------------------- #
# Commands: the board decides in the GUI, the worker carries it out
# --------------------------------------------------------------------- #
def _command(client, kind="run_sprint", token="token-alice", **payload):
    return client.post(
        f"{base()}/milestones/M1/commands",
        json={"kind": kind, **payload},
        headers={"Authorization": f"Bearer {token}"},
    )


def test_only_the_board_decides_and_one_thing_at_a_time(setup) -> None:
    client, _ = setup
    register(client)
    ApiMilestoneStore(worker(client)).create(
        {"milestone_id": "M1", "status": "running"}
    )
    assert _command(client, token="token-carol", sprint=1).status_code == 403
    assert _command(client, token="token-bob", sprint=1).status_code == 403
    assert _command(client, sprint=0).status_code == 422
    assert _command(client, "review_sprint", sprint=1).status_code == 422  # no decision
    assert _command(client, "deploy").status_code == 422
    first = _command(client, sprint=1)
    assert first.status_code == 201 and first.json()["requested_by"] == "alice"
    again = _command(client, sprint=1)
    assert again.status_code == 409 and "still pending" in again.json()["detail"]
    # Members see the queue.
    listed = client.get(
        f"{base()}/milestones/M1/commands",
        headers={"Authorization": "Bearer token-carol"},
    ).json()["commands"]
    assert [c["kind"] for c in listed] == ["run_sprint"]
    # A command for a milestone that does not exist is refused.
    assert (
        client.post(
            f"{base()}/milestones/M9/commands",
            json={"kind": "finish"},
            headers={"Authorization": "Bearer token-alice"},
        ).status_code
        == 404
    )


def test_the_worker_claims_finishes_and_abandons(setup) -> None:
    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create({"milestone_id": "M1", "status": "running"})
    command_id = _command(client, sprint=1).json()["command_id"]
    member = {"Authorization": "Bearer token-alice"}
    assert (
        client.post(f"{base()}/commands/claim", json={}, headers=member).status_code
        == 403
    )
    claimed = api.call("POST", "/commands/claim", json_body={})["command"]
    assert (claimed["command_id"], claimed["status"]) == (command_id, "running")
    assert api.call("POST", "/commands/claim", json_body={})["command"] is None
    # Another worker cannot finish it.
    register(client, service="factory-other")
    other = worker(client, service="factory-other")
    with pytest.raises(FactoryApiError, match="409"):
        other.call(
            "POST",
            f"/commands/{command_id}/finish",
            json_body={"status": "done", "outcome": "x"},
        )
    done = api.call(
        "POST",
        f"/commands/{command_id}/finish",
        json_body={"status": "done", "outcome": "sprint 1: awaiting_review"},
    )
    assert done["status"] == "done"
    # A command cut off by a restart ends as failed and frees the milestone.
    second = _command(client, "finish").json()["command_id"]
    api.call("POST", "/commands/claim", json_body={})
    assert api.call("POST", "/commands/abandon")["abandoned"] == [second]
    assert _command(client, "approve").status_code == 201


def test_the_worker_reads_the_pipeline_through_its_own_identity(setup) -> None:
    client, _ = setup
    register(client)
    with pytest.raises(FactoryApiError, match="404"):
        worker(client).call("GET", "/pipelines/wf-unknown")


def test_the_worker_sees_the_pipeline_as_a_member_does(
    setup, tmp_path, monkeypatch
) -> None:
    from pathlib import Path

    from runtime.pipeline_registry import get_pipeline_registry

    kravspec = Path("docs/plan/kravspec/husregel-register.yaml").resolve()
    monkeypatch.chdir(tmp_path)  # the orchestrator keeps a state file in the cwd
    client, _ = setup
    register(client)
    runtime = client.app.dependency_overrides[get_dor]()
    orchestrator = get_pipeline_registry(runtime, organization_id="org-a").orchestrator
    workflow_id = orchestrator.start_pipeline(
        requirements_yaml=kravspec.read_text(),
        organization_id="org-a",
        created_by="alice",
    )
    seen = worker(client).call("GET", f"/pipelines/{workflow_id}")
    assert seen["pipeline"]["workflow_id"] == workflow_id
    assert (
        seen["pipeline"]["current_state"]
        == orchestrator.get_pipeline_status(workflow_id)["current_state"]
    )
    assert {"id", "name", "resolved", "pending"} <= set(seen["gates"][0])
    # The worker's identity exists only in org-a.
    with pytest.raises(FactoryApiError, match="sign-in failed"):
        FactoryApi(
            "http://testserver",
            "org-b",
            service_id="factory-athos",
            credential=CREDENTIAL,
            session=client,
        ).call("GET", f"/pipelines/{workflow_id}")


# --------------------------------------------------------------------- #
# Factory setup in the web app
# --------------------------------------------------------------------- #
@pytest.fixture
def stored_keys(setup, tmp_path, monkeypatch):
    """The DOR database of the fixture, with an encryption root and two keys."""
    from services.bot_provider_credentials import BotProviderCredentialStore

    client, _ = setup
    runtime = client.app.dependency_overrides[get_dor]()
    monkeypatch.setenv("DOR_ENCRYPTION_KEY", "test-root-" + "k" * 40)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'dor.db'}")
    monkeypatch.setenv("DOR_RUNTIME_ROLE", "api")
    store = BotProviderCredentialStore(runtime.database)
    store.put("org-a", "anthropic-api", api_key="sk-ant-real", updated_by="alice")
    store.put("org-a", "openai-api", api_key="sk-openai-real", updated_by="alice")
    # get_dor() is cached per process; this test's database is its own.
    get_dor.cache_clear()
    yield client
    get_dor.cache_clear()


def test_the_setup_page_shows_what_is_stored_never_a_key(stored_keys) -> None:
    client = stored_keys
    shown = client.get(
        f"{base()}/setup", headers={"Authorization": "Bearer token-carol"}
    )
    body = shown.json()
    assert body["encryption_ready"] is True and body["applied"] is None
    assert body["forgejo"] == {"configured": False, "url": None, "owner": None}
    assert body["redmine"] == {"configured": False}
    configured = {
        c["connection_id"]: c["credential_configured"] for c in body["connections"]
    }
    assert configured == {
        "anthropic-api": True,
        "openai-api": True,
        "mistral-api": False,
    }
    assert "sk-ant-real" not in shown.text and "key_env" not in shown.text
    roles = {r["role"]: r["brand"] for r in body["roles"]}
    assert roles["code_auditor"] == "mistral" and roles["architect"] == "anthropic"


def test_a_setup_that_cannot_run_is_refused(stored_keys, monkeypatch) -> None:
    import api.dependencies as deps
    from services.bot_llm_runtime import BotModelResolutionError

    def unresolvable(organization_id, profile_id):
        if "mistral" in profile_id or profile_id in {
            "fr-architecture-reviewer",
            "fr-code-auditor",
        }:
            raise BotModelResolutionError("connection mistral-api has no credential")
        return object()

    monkeypatch.setattr(deps, "resolve_bot_model_for", unresolvable)
    refused = stored_keys.put(
        f"{base()}/setup", json={}, headers={"Authorization": "Bearer token-alice"}
    )
    assert refused.status_code == 409
    assert (
        "code_auditor: connection mistral-api has no credential"
        in refused.json()["detail"]
    )
    member = stored_keys.put(
        f"{base()}/setup", json={}, headers={"Authorization": "Bearer token-carol"}
    )
    assert member.status_code == 403


def test_an_applied_setup_is_what_the_factory_reads(stored_keys, monkeypatch) -> None:
    import api.dependencies as deps
    from execution.factory_setup import agent_key, profile_for

    monkeypatch.setattr(deps, "resolve_bot_model_for", lambda org, profile: object())
    applied = stored_keys.put(
        f"{base()}/setup",
        json={"catalog_log": ["created connection anthropic-api"]},
        headers={"Authorization": "Bearer token-alice"},
    )
    assert applied.status_code == 200
    assert applied.json()["applied_by"] == "alice"
    # The roles come from DOR, not the environment.
    monkeypatch.setenv("DOR_CODE_AUDITOR_BOT_PROFILE", "from-env")
    assert profile_for("org-a", "code_auditor", "DOR_CODE_AUDITOR_BOT_PROFILE") == (
        "fr-code-auditor"
    )
    # Another organization without a setup falls back to the environment.
    assert profile_for("org-b", "code_auditor", "DOR_CODE_AUDITOR_BOT_PROFILE") == (
        "from-env"
    )
    # The coding agents' keys are decrypted from DOR per job.
    assert agent_key("org-a", "coder") == ("codex", "openai", "sk-openai-real")
    assert agent_key("org-a", "test_designer")[2] == "sk-ant-real"


def _project(sessions, project_id: str, name: str) -> None:
    from infrastructure.persistence.models import ProjectModel

    now = datetime.now(timezone.utc)
    with sessions() as session:
        session.add(
            ProjectModel(
                id=project_id,
                organization_id="org-a",
                name=name,
                description="",
                status="draft",
                contract_version="1",
                intent={},
                intent_fingerprint="0" * 64,
                project_fingerprint="0" * 64,
                created_by="alice",
                created_at=now,
                updated_at=now,
                revision=0,
            )
        )
        session.commit()


def test_factories_and_the_projects_that_use_them(setup) -> None:
    from execution.factories import CUSTOM_SKELETON

    client, sessions = setup
    _project(sessions, "husregel", "Husregel-register")
    base = "/api/v1/factory/organizations/org-a"
    alice = {"Authorization": "Bearer token-alice"}
    carol = {"Authorization": "Bearer token-carol"}

    listed = client.get(f"{base}/factories", headers=carol).json()
    assert [t["template"] for t in listed["templates"]] == ["software", "custom"]
    assert listed["factories"] == []  # the software factory is not set up yet
    assert listed["custom_skeleton"] == CUSTOM_SKELETON

    body = {"name": "Marketingkampagne", "catalog_yaml": CUSTOM_SKELETON}
    assert client.put(f"{base}/factories/marketing", json=body, headers=carol).status_code == 403
    saved = client.put(f"{base}/factories/marketing", json=body, headers=alice)
    assert saved.status_code == 200, saved.text
    broken = client.put(
        f"{base}/factories/marketing",
        json={**body, "catalog_yaml": "roles: []"},
        headers=alice,
    )
    assert broken.status_code == 422 and broken.json()["detail"]["error"] == "factory_invalid"

    projects = client.get(f"{base}/projects", headers=carol).json()
    assert projects == [
        {
            "project_id": "husregel",
            "name": "Husregel-register",
            "status": "draft",
            "factory_id": None,
            "key": None,
        }
    ]
    path = f"{base}/projects/husregel/factory"
    assert client.put(path, json={"factory_id": "marketing"}, headers=carol).status_code == 403
    assert client.put(path, json={"factory_id": "software"}, headers=alice).status_code == 422
    assert client.put(path, json={"factory_id": "marketing"}, headers=alice).status_code == 200
    assert client.put(f"{base}/projects/ukendt/factory", json={"factory_id": "marketing"}, headers=alice).status_code == 404
    assigned = client.get(f"{base}/projects", headers=carol).json()[0]
    assert (assigned["factory_id"], assigned["key"]) == ("marketing", "husregel-register")
    assert client.get("/api/v1/factory/organizations/org-a/projects", headers={"Authorization": "Bearer token-bob"}).status_code == 403


def test_start_merge_and_take_change_can_be_ordered(setup) -> None:
    """Every command the GUI offers is accepted by the store (start and merge were not)."""
    _, sessions = setup
    store = FactoryRunStore(sessions)
    started = store.request_command("org-a", "M7", "start", {"workflow_id": "wf-1", "review_mode": "exceptions"}, "alice")
    assert started["payload"] == {"workflow_id": "wf-1", "review_mode": "exceptions"}
    store.create_milestone("org-a", {"milestone_id": "M8", "status": "approved"})
    assert store.request_command("org-a", "M8", "merge", {}, "alice")["kind"] == "merge"
    store.create_milestone("org-a", {"milestone_id": "M9", "status": "running"})
    with pytest.raises(FactoryRunError, match="names the pipeline"):
        store.request_command("org-a", "M9", "take_change", {}, "alice")
    change = store.request_command("org-a", "M9", "take_change", {"workflow_id": "wf-2"}, "alice")
    assert change["payload"] == {"workflow_id": "wf-2"}
    with pytest.raises(FactoryRunNotFound):
        store.request_command("org-a", "M10", "take_change", {"workflow_id": "wf-2"}, "alice")


# --------------------------------------------------------------------- #
# Forgejo PR read-back (D1: GAP-14/42)
# --------------------------------------------------------------------- #
def test_forgejo_pr_status_requires_configured_integration(setup) -> None:
    client, _ = setup
    response = client.get(
        f"{base()}/forgejo/pr-status",
        params={"repo": "dor", "number": 7},
        headers={"Authorization": "Bearer token-alice"},
    )
    assert response.status_code == 502
    assert "not configured" in response.json()["detail"]


def test_forgejo_pr_status_returns_normalized_state_without_secrets(
    setup, monkeypatch
) -> None:
    import services.forgejo_pr_status
    from services.forgejo_pr_status import CheckStatus, PullRequestStatus

    monkeypatch.setattr(
        services.forgejo_pr_status,
        "fetch_pull_request_status_from_settings",
        lambda *args, **kwargs: PullRequestStatus(
            number=7,
            state="open",
            merged=False,
            title="feat: dialog",
            head_sha="a" * 40,
            url="https://forge.example/org/dor/pulls/7",
            checks=(CheckStatus(context="test", state="success"),),
        ),
    )
    client, _ = setup
    response = client.get(
        f"{base()}/forgejo/pr-status",
        params={"repo": "dor", "number": 7},
        headers={"Authorization": "Bearer token-alice"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["number"] == 7 and body["state"] == "open"
    assert body["all_checks_passed"] is True
    assert body["checks"] == [
        {"context": "test", "state": "success", "target_url": ""}
    ]
    assert "token" not in body


def test_forgejo_pr_status_requires_membership(setup) -> None:
    client, _ = setup
    response = client.get(
        f"{base('org-b')}/forgejo/pr-status",
        params={"repo": "dor", "number": 7},
        headers={"Authorization": "Bearer token-carol"},
    )
    assert response.status_code == 403


# --------------------------------------------------------------------- #
# Run timeline: one bot attempt per row (D1: GAP-34/40/41/42)
# --------------------------------------------------------------------- #
def test_run_timeline_groups_one_attempt_per_row_with_tests_and_decision(setup) -> None:
    from execution.factory_events import record

    client, _ = setup
    register(client)
    api = worker(client)
    store = ApiMilestoneStore(api)
    store.create({"milestone_id": "M9", "status": "running", "packages": {}})
    api.send_events(
        [
            record("package_started", "start", milestone_id="M9", package="module-a"),
            record(
                "coder_started",
                "Forsøg 1 (initial): claude-code",
                milestone_id="M9",
                package="module-a",
                attempt=1,
                attempt_kind="initial",
                agent="claude-code",
                model=None,
            ),
            record(
                "coder_finished",
                "Forsøg 1: delivered, 12,0 s",
                milestone_id="M9",
                package="module-a",
                attempt=1,
                status="delivered",
                reason=None,
                branch="factory/module-a-a1",
                head_sha="a" * 40,
                log_reference="sha256:" + "1" * 64,
                job={
                    "role": "coder",
                    "started_at": "2026-12-03T10:00:00+00:00",
                    "finished_at": "2026-12-03T10:00:12+00:00",
                    "seconds": 12.0,
                    "resources": {
                        "execution_id": "wf-9",
                        "cpu_seconds": 4.31,
                        "max_rss_kb": 1048576,
                        "disk_bytes": 52428800,
                        "disk_files": 312,
                    },
                    "tests": {
                        "argv": ["make", "test"],
                        "source": "Makefile: test target",
                        "status": "passed",
                        "exit_code": 0,
                        "duration_seconds": 8.4,
                    },
                },
            ),
            record(
                "tests_finished",
                "Forsøg 1: tests passed (8.4 s)",
                milestone_id="M9",
                package="module-a",
                attempt=1,
                status="passed",
                argv=["make", "test"],
                source="Makefile: test target",
                exit_code=0,
                duration_seconds=8.4,
            ),
            record(
                "decision",
                "Forsøg 1: passed",
                milestone_id="M9",
                package="module-a",
                attempt=1,
                decision="passed",
                reason="all controls passed",
            ),
        ]
    )
    reader = {"Authorization": "Bearer token-carol"}
    timeline = client.get(
        f"{base()}/milestones/M9/run-timeline", headers=reader
    ).json()
    attempts = timeline["attempts"]
    assert len(attempts) == 1
    row = attempts[0]
    assert row["package"] == "module-a"
    assert row["attempt"] == 1 and row["attempt_kind"] == "initial"
    assert row["agent"] == "claude-code" and row["model"] is None
    assert row["status"] == "delivered"
    assert row["branch"] == "factory/module-a-a1"
    assert row["coder_seconds"] == 12.0
    assert row["resources"] == {
        "execution_id": "wf-9",
        "cpu_seconds": 4.31,
        "max_rss_kb": 1048576,
        "disk_bytes": 52428800,
        "disk_files": 312,
    }
    assert row["tests"] == {
        "argv": ["make", "test"],
        "source": "Makefile: test target",
        "status": "passed",
        "exit_code": 0,
        "duration_seconds": 8.4,
    }
    assert row["decision"] == "passed" and row["decision_reason"] == "all controls passed"
    assert row["finished_at"]


def test_run_timeline_shows_an_open_attempt_when_the_run_crashes(setup) -> None:
    from execution.factory_events import record

    client, _ = setup
    register(client)
    api = worker(client)
    store = ApiMilestoneStore(api)
    store.create({"milestone_id": "M10", "status": "running", "packages": {}})
    api.send_events(
        [
            record(
                "coder_started",
                "Forsøg 1 (initial): claude-code",
                milestone_id="M10",
                attempt=1,
                attempt_kind="initial",
                agent="claude-code",
            ),
            record(
                "coder_finished",
                "Forsøg 1: failed (agent exited with code 1)",
                milestone_id="M10",
                attempt=1,
                level="warning",
                status="failed",
                reason="agent exited with code 1",
            ),
        ]
    )
    reader = {"Authorization": "Bearer token-carol"}
    timeline = client.get(
        f"{base()}/milestones/M10/run-timeline", headers=reader
    ).json()
    attempts = timeline["attempts"]
    assert len(attempts) == 1
    row = attempts[0]
    assert row["status"] == "failed" and row["reason"] == "agent exited with code 1"
    assert row["tests"] is None and row["decision"] is None
    assert row["branch"] is None and row["log_reference"] is None


# --------------------------------------------------------------------- #
# Command feed: one executed command per row (D1: GAP-35/37)
# --------------------------------------------------------------------- #
def test_command_feed_lists_agent_test_and_suite_rows(setup) -> None:
    from execution.factory_events import record

    client, _ = setup
    register(client)
    api = worker(client)
    store = ApiMilestoneStore(api)
    store.create({"milestone_id": "M11", "status": "running", "packages": {}})
    api.send_events(
        [
            record(
                "coder_started",
                "Forsøg 1 (initial): claude-code",
                milestone_id="M11",
                package="module-a",
                attempt=1,
                attempt_kind="initial",
                agent="claude-code",
            ),
            record(
                "coder_finished",
                "Forsøg 1: delivered, 12,0 s",
                milestone_id="M11",
                package="module-a",
                attempt=1,
                status="delivered",
                job={"seconds": 12.0},
            ),
            record(
                "tests_finished",
                "Forsøg 1: tests passed (8.4 s)",
                milestone_id="M11",
                package="module-a",
                attempt=1,
                status="passed",
                argv=["make", "test"],
                exit_code=0,
                duration_seconds=8.4,
            ),
            record(
                "suite_started",
                "Hele testsuiten kører",
                milestone_id="M11",
                head_sha="a" * 40,
            ),
            record(
                "suite_finished",
                "Hele testsuiten: passed (exit 0)",
                milestone_id="M11",
                status="passed",
                exit_code=0,
            ),
        ]
    )
    reader = {"Authorization": "Bearer token-carol"}
    feed = client.get(
        f"{base()}/milestones/M11/command-feed", headers=reader
    ).json()["commands"]

    assert [(row["kind"], row["status"]) for row in feed] == [
        ("agent", "delivered"),
        ("test", "passed"),
        ("suite", "passed"),
    ]
    assert feed[1]["command"] == "make test"
    assert feed[1]["duration_seconds"] == 8.4
    assert feed[1]["agent"] == "claude-code"


def test_command_feed_shows_a_hung_command_as_running(setup) -> None:
    from execution.factory_events import record

    client, _ = setup
    register(client)
    api = worker(client)
    store = ApiMilestoneStore(api)
    store.create({"milestone_id": "M12", "status": "running", "packages": {}})
    api.send_events(
        [
            record(
                "coder_started",
                "Forsøg 1 (initial): claude-code",
                milestone_id="M12",
                package="module-a",
                attempt=1,
                attempt_kind="initial",
                agent="claude-code",
            ),
        ]
    )
    reader = {"Authorization": "Bearer token-carol"}
    feed = client.get(
        f"{base()}/milestones/M12/command-feed", headers=reader
    ).json()["commands"]

    assert len(feed) == 1
    assert feed[0]["status"] == "running"
    assert feed[0]["finished_at"] is None


def test_command_feed_requires_membership(setup) -> None:
    client, _ = setup
    response = client.get(
        f"{base('org-b')}/milestones/M1/command-feed",
        headers={"Authorization": "Bearer token-carol"},
    )
    assert response.status_code == 403


def test_run_timeline_requires_membership(setup) -> None:
    client, _ = setup
    register(client)
    response = client.get(
        f"{base('org-b')}/milestones/M1/run-timeline",
        headers={"Authorization": "Bearer token-carol"},
    )
    assert response.status_code == 403


def _manifest(execution_id: str, receipt_id: str, status: str, exit_code: int | None):
    import hashlib

    return {
        "schema_version": 1,
        "receipt_id": receipt_id,
        "execution_id": execution_id,
        "milestone_id": "M1",
        "requested_actor_id": "alice",
        "stage": "sprint_integrated",
        "candidate": {
            "commit_sha": "a" * 40,
            "tree_sha": "b" * 40,
            "commit_sha_after": "a" * 40,
            "tree_sha_after": "b" * 40,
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


def test_a_failed_receipt_opens_one_incident_and_retries_do_not_duplicate(setup):
    """#353: one failed execution, one tenant-scoped incident, bound evidence."""
    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    failed = _manifest("execution-001", "receipt-001", "failed", 1)
    saved = api.record_execution_receipt(failed)

    member = {"Authorization": "Bearer token-alice"}
    listed = client.get(f"{base()}/milestones/M1/incidents", headers=member)
    assert listed.status_code == 200
    incidents = listed.json()["incidents"]
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident["status"] == "open"
    assert incident["lifecycle_version"] == 1
    assert incident["receipt_id"] == "receipt-001"
    assert incident["execution_id"] == "execution-001"
    assert incident["receipt_manifest_sha256"] == saved["manifest_sha256"]
    assert incident["candidate_commit_sha"] == "a" * 40
    assert incident["candidate_tree_sha"] == "b" * 40
    assert incident["summary"] == "sprint_integrated failed on aaaaaaaaaaaa exit 1"
    assert "output" not in incident and "manifest" not in incident

    # A retry of the same execution does not duplicate the incident.
    api.record_execution_receipt(failed)
    again = client.get(f"{base()}/milestones/M1/incidents", headers=member)
    assert [i["incident_id"] for i in again.json()["incidents"]] == [
        incident["incident_id"]
    ]

    # A passed receipt never opens an incident.
    api.record_execution_receipt(_manifest("execution-002", "receipt-002", "passed", 0))
    assert len(client.get(f"{base()}/milestones/M1/incidents", headers=member).json()["incidents"]) == 1

    # A second failed execution opens its own incident.
    api.record_execution_receipt(_manifest("execution-003", "receipt-003", "failed", 1))
    assert len(client.get(f"{base()}/milestones/M1/incidents", headers=member).json()["incidents"]) == 2

    # The detail view carries the append-only history.
    detail = client.get(
        f"{base()}/incidents/{incident['incident_id']}", headers=member
    )
    assert detail.status_code == 200
    transitions = detail.json()["transitions"]
    assert [t["seq"] for t in transitions] == [1]
    assert transitions[0]["to_status"] == "open"
    assert transitions[0]["from_status"] is None

    # Another organization sees nothing, and strangers are refused outright.
    register(client, org="org-b", token="token-bob", service="factory-bob")
    other_api = worker(client, org="org-b", service="factory-bob")
    ApiMilestoneStore(other_api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    other_api.record_execution_receipt(
        _manifest("execution-org-b", "receipt-org-b", "failed", 1)
    )
    bob = {"Authorization": "Bearer token-bob"}
    assert [
        i["execution_id"]
        for i in client.get(f"{base('org-b')}/milestones/M1/incidents", headers=bob).json()["incidents"]
    ] == ["execution-org-b"]
    assert client.get(
        f"{base('org-b')}/milestones/M1/incidents", headers=member
    ).status_code == 403

    # A non-admin member cannot forge a transition; only the board decides.
    forbidden = client.post(
        f"{base()}/incidents/{incident['incident_id']}/transitions",
        json={"to_status": "acknowledged", "note": "hi"},
        headers={"Authorization": "Bearer token-carol"},
    )
    assert forbidden.status_code == 403


def test_the_incident_lifecycle_is_versioned_and_authorized(setup):
    """#353: acknowledged and resolved are audited steps; wrong moves are refused."""
    client, sessions = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    api.record_execution_receipt(_manifest("execution-001", "receipt-001", "failed", 1))
    admin = {"Authorization": "Bearer token-alice"}
    incident = client.get(f"{base()}/milestones/M1/incidents", headers=admin).json()[
        "incidents"
    ][0]
    incident_id = incident["incident_id"]

    def transition(to_status, expected_version=None, headers=admin):
        body = {"to_status": to_status, "note": f"moving to {to_status}"}
        if expected_version is not None:
            body["expected_version"] = expected_version
        return client.post(
            f"{base()}/incidents/{incident_id}/transitions", json=body, headers=headers
        )

    # An unknown status is refused before it reaches the store.
    assert transition("closed").status_code == 422

    # open -> acknowledged -> resolved, each step versioned and append-only.
    acknowledged = transition("acknowledged", expected_version=1)
    assert acknowledged.status_code == 200
    assert acknowledged.json()["status"] == "acknowledged"
    assert acknowledged.json()["lifecycle_version"] == 2

    # A stale expected_version cannot ride on the acknowledged state.
    stale = transition("resolved", expected_version=1)
    assert stale.status_code == 409

    resolved = transition("resolved", expected_version=2)
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"

    # Resolved incidents can be reopened, but the past cannot be rewritten.
    reopened = transition("open", expected_version=3)
    assert reopened.status_code == 200
    assert transition("open").status_code == 422
    assert transition("resolved", expected_version=4).status_code == 200

    detail = client.get(f"{base()}/incidents/{incident_id}", headers=admin)
    seqs = [t["seq"] for t in detail.json()["transitions"]]
    moves = [(t["from_status"], t["to_status"]) for t in detail.json()["transitions"]]
    assert seqs == [1, 2, 3, 4, 5]
    assert moves == [
        (None, "open"),
        ("open", "acknowledged"),
        ("acknowledged", "resolved"),
        ("resolved", "open"),
        ("open", "resolved"),
    ]
    # The registration is the worker's doing; the moves are the board's.
    actors = [t["actor"] for t in detail.json()["transitions"]]
    assert actors[0].startswith("factory-athos")
    assert actors[1:] == ["alice", "alice", "alice", "alice"]

    # A nonexistent incident is a 404, never a silent success.
    missing = client.post(
        f"{base()}/incidents/does-not-exist/transitions",
        json={"to_status": "acknowledged"},
        headers=admin,
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "no incident does-not-exist"


def test_the_worker_heartbeat_persists_liveness_for_its_own_instance(setup) -> None:
    client, sessions = setup
    register(client)
    api = worker(client)

    body = api.call("POST", "/worker-heartbeat")

    assert body["service_id"] == "factory-athos"
    assert body["instance_id"] == "athos"
    assert body["organization_id"] == "org-a"
    assert body["last_seen_at"]
    from infrastructure.persistence.worker_identity_models import (
        WorkerServiceIdentityModel,
    )

    with sessions() as session:
        row = session.get(
            WorkerServiceIdentityModel, ("org-a", "factory-athos")
        )
        assert row.last_instance_id == "athos"
        assert row.last_seen_at is not None


def test_heartbeat_requires_a_worker_token_of_the_right_organization(setup) -> None:
    client, _ = setup
    register(client)
    api = worker(client)
    api.call("GET", "/milestones")
    token = api._token

    assert (
        client.post(f"{base()}/worker-heartbeat").status_code == 401
    )  # no credentials
    member = {"Authorization": "Bearer token-alice"}
    assert (
        client.post(f"{base()}/worker-heartbeat", headers=member).status_code == 401
    )  # user tokens never heartbeat
    stranger = {"Authorization": f"Bearer {token}"}
    assert (
        client.post(
            f"{base('org-b')}/worker-heartbeat", headers=stranger
        ).status_code
        == 403
    )  # the token is bound to its organization


def test_a_disabled_worker_cannot_heartbeat(setup) -> None:
    client, sessions = setup
    register(client)
    api = worker(client)
    api.call("GET", "/milestones")
    from infrastructure.persistence.database import apply_tenant_context
    from infrastructure.persistence.worker_identity_models import (
        WorkerServiceIdentityModel,
    )

    with sessions() as session, session.begin():
        apply_tenant_context(session, "org-a")
        session.get(
            WorkerServiceIdentityModel, ("org-a", "factory-athos")
        ).disabled = True

    with pytest.raises(FactoryApiError):
        api.call("POST", "/worker-heartbeat")


def test_agent_log_uploads_carry_an_authoritative_workflow_edge(setup) -> None:
    import hashlib
    import json as _json

    from services.factory_api_client import ApiAgentLogStore

    client, sessions = setup
    register(client)
    logs = ApiAgentLogStore(worker(client))
    entry = {"prompt": "build it", "stream": ["a"]}
    digest = hashlib.sha256(
        _json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    reference = logs.put(entry, workflow_id="wf-1")
    assert reference == f"sha256:{digest}"

    from infrastructure.persistence.factory_run_store import FactoryRunStore

    store = FactoryRunStore(sessions)
    assert store.agent_log_workflow("org-a", digest) == "wf-1"

    # A replay naming another workflow is refused; the edge is never rewritten.
    with pytest.raises(Exception, match="409"):
        logs.put(entry, workflow_id="wf-2")

    # An edgeless replay is tolerated and keeps the persisted edge.
    assert logs.put(entry) == reference
    store = FactoryRunStore(sessions)
    assert store.agent_log_workflow("org-a", digest) == "wf-1"


def test_agent_log_content_rejects_non_canonical_workflow_ids() -> None:
    from api.endpoints.factory_runs import AgentLogContent
    from pydantic import ValidationError

    assert AgentLogContent(content='{"x":1}', workflow_id="wf-1").workflow_id == "wf-1"
    assert AgentLogContent(content='{"x":1}').workflow_id is None
    for bad in (" wf-1", "wf-1 ", "wf 1", ""):
        with pytest.raises(ValidationError):
            AgentLogContent(content='{"x":1}', workflow_id=bad)


def test_repair_verification_requires_a_new_unchanged_candidate_receipt(setup):
    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )

    failed = _manifest("failed-exec", "failed-receipt", "failed", 1)
    failed["stage"] = "tests"
    api.record_execution_receipt(failed)
    admin = {"Authorization": "Bearer token-alice"}
    incident = client.get(
        f"{base()}/milestones/M1/incidents", headers=admin
    ).json()["incidents"][0]

    diagnosis_response = client.post(
        f"{base()}/incidents/{incident['incident_id']}/diagnoses",
        json={"exit_code": 1, "detail": "pytest failed"},
        headers=admin,
    )
    assert diagnosis_response.status_code == 200, diagnosis_response.text
    diagnosis_id = diagnosis_response.json()["diagnosis_id"]
    assignment_response = client.post(
        f"{base()}/diagnoses/{diagnosis_id}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    )
    assert assignment_response.status_code == 200, assignment_response.text
    assignment = assignment_response.json()
    assert assignment["failed_tree_sha"] == "b" * 40

    # A passing run of the exact failed commit/tree is stale evidence, not a repair.
    stale = _manifest("stale-exec", "stale-receipt", "passed", 0)
    stale["stage"] = "tests"
    api.record_execution_receipt(stale)
    stale_verification = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={
            "verifier_producer": "openai",
            "evidence_receipt_id": "stale-receipt",
            "expected_version": 1,
        },
        headers=admin,
    )
    assert stale_verification.status_code == 422, stale_verification.text
    assert "repaired candidate" in stale_verification.json()["detail"]

    # The worker chain records the delivered repair's own candidate, once.
    candidate_response = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/candidate",
        json={"commit_sha": "d" * 40, "tree_sha": "e" * 40, "expected_version": 1},
        headers={"Authorization": f"Bearer {worker_token(client)}"},
    )
    assert candidate_response.status_code == 200, candidate_response.text
    assert candidate_response.json()["repair_candidate_commit_sha"] == "d" * 40
    assert candidate_response.json()["lifecycle_version"] == 2

    # A passing run on a different commit and tree, unchanged during the run, is valid.
    repaired = _manifest("repaired-exec", "repaired-receipt", "passed", 0)
    repaired["stage"] = "tests"
    repaired["candidate"] = {
        "commit_sha": "d" * 40,
        "tree_sha": "e" * 40,
        "commit_sha_after": "d" * 40,
        "tree_sha_after": "e" * 40,
        "working_tree_sha256_before": "f" * 64,
        "working_tree_sha256_after": "f" * 64,
        "unchanged": True,
    }
    api.record_execution_receipt(repaired)
    verified = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={
            "verifier_producer": "openai",
            "evidence_receipt_id": "repaired-receipt",
            "expected_version": 2,
        },
        headers=admin,
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "verified"
    assert verified.json()["incident"]["status"] == "resolved"


def test_repair_candidate_recording_is_one_shot_and_worker_only(setup):
    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    failed = _manifest("failed-exec", "failed-receipt", "failed", 1)
    failed["stage"] = "tests"
    api.record_execution_receipt(failed)
    admin = {"Authorization": "Bearer token-alice"}
    incident = client.get(
        f"{base()}/milestones/M1/incidents", headers=admin
    ).json()["incidents"][0]
    diagnosis_id = client.post(
        f"{base()}/incidents/{incident['incident_id']}/diagnoses",
        json={"exit_code": 1, "detail": "pytest failed"},
        headers=admin,
    ).json()["diagnosis_id"]
    assignment = client.post(
        f"{base()}/diagnoses/{diagnosis_id}/repair-assignments",
        json={"repair_producer": "anthropic", "verifier_producer": "openai"},
        headers=admin,
    ).json()
    candidate_url = (
        f"{base()}/repair-assignments/{assignment['assignment_id']}/candidate"
    )
    worker_headers = {"Authorization": f"Bearer {worker_token(client)}"}

    # Verification is refused before any candidate is recorded. The receipt
    # runs on a different candidate than the failed one, so the stale-candidate
    # check passes and the missing-recording check is what fires.
    passed = _manifest("passed-exec", "passed-receipt", "passed", 0)
    passed["stage"] = "tests"
    passed["candidate"] = {
        "commit_sha": "d" * 40,
        "tree_sha": "e" * 40,
        "commit_sha_after": "d" * 40,
        "tree_sha_after": "e" * 40,
        "working_tree_sha256_before": "f" * 64,
        "working_tree_sha256_after": "f" * 64,
        "unchanged": True,
    }
    api.record_execution_receipt(passed)
    early = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "passed-receipt"},
        headers=admin,
    )
    assert early.status_code == 422, early.text
    assert "no recorded repair candidate" in early.json()["detail"]

    # Only the worker chain records the candidate; a member is refused.
    member = client.post(
        candidate_url,
        json={"commit_sha": "d" * 40, "tree_sha": "e" * 40},
        headers=admin,
    )
    assert member.status_code == 403, member.text

    recorded = client.post(
        candidate_url,
        json={"commit_sha": "d" * 40, "tree_sha": "e" * 40},
        headers=worker_headers,
    )
    assert recorded.status_code == 200, recorded.text

    # The recording is immutable: identical retry is idempotent, another
    # candidate is a conflict, and a malformed SHA is a validation error.
    retry = client.post(
        candidate_url,
        json={"commit_sha": "d" * 40, "tree_sha": "e" * 40},
        headers=worker_headers,
    )
    assert retry.status_code == 200, retry.text
    conflict = client.post(
        candidate_url,
        json={"commit_sha": "9" * 40, "tree_sha": "e" * 40},
        headers=worker_headers,
    )
    assert conflict.status_code == 409, conflict.text
    malformed = client.post(
        candidate_url,
        json={"commit_sha": "zz", "tree_sha": "e" * 40},
        headers=worker_headers,
    )
    assert malformed.status_code == 422, malformed.text

    # A receipt bound to any other candidate than the recorded one is not evidence.
    other = _manifest("other-exec", "other-receipt", "passed", 0)
    other["stage"] = "tests"
    other["candidate"] = {
        "commit_sha": "9" * 40,
        "tree_sha": "8" * 40,
        "commit_sha_after": "9" * 40,
        "tree_sha_after": "8" * 40,
        "working_tree_sha256_before": "f" * 64,
        "working_tree_sha256_after": "f" * 64,
        "unchanged": True,
    }
    api.record_execution_receipt(other)
    mismatch = client.post(
        f"{base()}/repair-assignments/{assignment['assignment_id']}/verification",
        json={"verifier_producer": "openai", "evidence_receipt_id": "other-receipt"},
        headers=admin,
    )
    assert mismatch.status_code == 422, mismatch.text
    assert "recorded repair candidate" in mismatch.json()["detail"]


def test_passed_receipt_rejects_nonzero_exit_or_mutated_candidate(setup):
    client, _ = setup
    register(client)
    api = worker(client)
    ApiMilestoneStore(api).create(
        {"milestone_id": "M1", "status": "running", "packages": {}}
    )
    nonzero = _manifest("bad-exit", "bad-exit-receipt", "passed", 1)
    with pytest.raises(FactoryApiError, match="422"):
        api.record_execution_receipt(nonzero)

    mutated = _manifest("mutated-candidate", "mutated-receipt", "passed", 0)
    mutated["candidate"]["tree_sha_after"] = "d" * 40
    mutated["candidate"]["unchanged"] = False
    with pytest.raises(FactoryApiError, match="422"):
        api.record_execution_receipt(mutated)
