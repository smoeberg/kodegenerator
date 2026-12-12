"""The execution correlation projection follows one workflow's evidence chain.

Issue #348 deliverable 2: a read-only correlation endpoint that joins the
authoritative pipeline snapshot with the tenant-scoped, sequence-ordered
event chain, without ever exposing event metadata payloads. Sources without
an authoritative edge to the workflow are named as gaps, never guessed.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.endpoints import execution_overview
from domain.actor import Actor, ActorType
from domain.event import Event, EventType
from domain.organization import Organization
from infrastructure.persistence.repositories import EventStore
from runtime.core import DORRuntime
from runtime.pipeline_registry import get_pipeline_registry, reset_pipeline_registry
from tests.kravspec_fixtures import ready_yaml

_REQUIREMENTS = ready_yaml(
    """
project_name: correlation-chain
project_description: prove the execution correlation projection
requirements:
  - id: REQ-001
    description: follow one evidence chain
    acceptance_criteria:
      - the chain is tenant-scoped and never leaks event payloads
"""
)

USERS = {
    "alice": User(username="alice", organization_id="org-a", full_name="alice"),
    "bob": User(username="bob", organization_id="org-b", full_name="bob"),
}


def _runtime(tmp_path, monkeypatch) -> DORRuntime:
    database_url = f"sqlite:///{tmp_path / 'correlation.db'}"
    monkeypatch.setenv("DOR_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DOR_PIPELINE_DATABASE_URL", database_url)
    monkeypatch.setenv("DOR_QUEUE_BACKEND", "database")
    monkeypatch.delenv("DOR_PIPELINE_STATE_ORGANIZATION_ID", raising=False)
    reset_pipeline_registry()
    runtime = DORRuntime(database_url)
    runtime.boot()
    return runtime


def _seed_identity(runtime: DORRuntime) -> None:
    for organization_id in ("org-a", "org-b"):
        runtime.create_organization(
            Organization(id=organization_id, name=organization_id)
        )
    runtime.register_actor(
        Actor(id="alice", type=ActorType.HUMAN, identity="alice"),
        organization_id="org-a",
    )
    runtime.register_actor(
        Actor(id="bob", type=ActorType.HUMAN, identity="bob"),
        organization_id="org-b",
    )


def _seed_events(runtime: DORRuntime, workflow_id: str, count: int = 3) -> None:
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
                    correlation_id=f"corr-{workflow_id[:8]}",
                    causation_id=f"cause-{index}",
                    metadata={"payload": f"secret-{index}"},
                )
            )
        session.commit()


def _seed_workflow_queue(runtime: DORRuntime, workflow_id: str) -> None:
    """Seed queue messages around the workflow's persisted queue edge."""
    from infrastructure.runtime.queue import QueueMessageModel

    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-workflow",
                topic="factory.work",
                payload={"work_package_id": "pkg-secret"},
                status="pending",
                attempts=0,
                available_at=now,
                workflow_id=workflow_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            QueueMessageModel(
                organization_id="org-a",
                id="m-unkeyed",
                topic="execution",
                payload={"execution_id": "exec-1"},
                status="pending",
                attempts=0,
                available_at=now,
                workflow_id=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    with runtime.database.session("org-b") as session:
        session.add(
            QueueMessageModel(
                organization_id="org-b",
                id="m-foreign",
                topic="factory.work",
                payload={"work_package_id": "foreign-secret"},
                status="pending",
                attempts=0,
                available_at=now,
                workflow_id=workflow_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def _chain(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    _seed_identity(runtime)
    workflow_id = get_pipeline_registry(
        runtime, organization_id="org-a"
    ).orchestrator.start_pipeline(
        _REQUIREMENTS,
        organization_id="org-a",
        created_by="alice",
    )
    _seed_events(runtime, workflow_id)
    return runtime, workflow_id


def _client(runtime: DORRuntime, username: str) -> TestClient:
    app = FastAPI()
    app.include_router(execution_overview.router)
    app.dependency_overrides[get_dor] = lambda: runtime
    app.dependency_overrides[get_current_active_user] = lambda: USERS[username]
    return TestClient(app)


def _correlation(client: TestClient, workflow_id: str, organization_id: str, **params):
    query = {"organization_id": organization_id, **params}
    return client.get(f"/api/v1/execution/{workflow_id}/correlation", params=query)


def test_the_correlation_chain_is_green_for_the_owning_organization(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    response = _correlation(client, workflow_id, "org-a")

    assert response.status_code == 200
    body = response.json()
    workflow = body["workflow"]
    assert workflow["workflow_id"] == workflow_id
    assert workflow["organization_id"] == "org-a"
    assert workflow["project_name"] == "correlation-chain"
    assert workflow["current_state"]
    assert isinstance(workflow["blocking_gate"], dict) or workflow["blocking_gate"] is None
    assert body["event_count"] == 3
    assert body["total_recorded_events"] == 3
    assert body["truncated"] is False
    sequences = [event["sequence"] for event in body["events"]]
    assert sequences == sorted(sequences)
    assert [event["correlation_id"] for event in body["events"]] == [
        f"corr-{workflow_id[:8]}"
    ] * 3
    assert [event["causation_id"] for event in body["events"]] == [
        "cause-0",
        "cause-1",
        "cause-2",
    ]
    assert body["freshness"]["fetched_at"]


def test_the_projection_never_exposes_event_metadata_payloads(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    for event in body["events"]:
        assert "metadata" not in event
    assert "secret-0" not in str(body)


def test_a_cross_tenant_workflow_is_not_found(tmp_path, monkeypatch) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "bob")

    response = _correlation(client, workflow_id, "org-b")

    assert response.status_code == 404
    assert response.json()["detail"] == "Pipeline not found"


def test_a_non_member_of_the_organization_is_forbidden(tmp_path, monkeypatch) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "bob")

    response = _correlation(client, workflow_id, "org-a")

    assert response.status_code == 403
    assert response.json()["detail"] == "Organization access denied"


def test_an_unknown_workflow_is_not_found(tmp_path, monkeypatch) -> None:
    runtime, _ = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    response = _correlation(client, "workflow-missing", "org-a")

    assert response.status_code == 404
    assert response.json()["detail"] == "Pipeline not found"


def test_the_chain_is_truncated_at_the_requested_limit(tmp_path, monkeypatch) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a", limit=2).json()

    assert body["event_count"] == 2
    assert body["total_recorded_events"] == 3
    assert body["truncated"] is True
    assert len(body["events"]) == 2


def test_the_queue_section_follows_the_workflows_messages(
    tmp_path, monkeypatch
) -> None:
    """Only the persisted workflow edge joins queue messages; never a guess."""
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_workflow_queue(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    queue = body["queue"]
    assert [row["message_id"] for row in queue["messages"]] == ["m-workflow"]
    assert queue["message_count"] == 1
    assert queue["note"]
    row = queue["messages"][0]
    assert row["workflow_id"] == workflow_id
    assert row["topic"] == "factory.work"
    # Redaction: queue payloads are never exposed in the correlation view.
    assert all("payload" not in row for row in queue["messages"])
    assert "pkg-secret" not in str(body)
    assert "foreign-secret" not in str(body)


def test_the_queue_section_is_empty_without_a_persisted_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    assert body["queue"]["messages"] == []
    assert body["queue"]["message_count"] == 0


def test_unlinked_sources_are_named_as_explicit_gaps(tmp_path, monkeypatch) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    unlinked = body["unlinked"]
    # agent_logs left the unlinked set in migration 049 (persisted upload edge)
    # and decisions left it as a snapshot projection; the unlinked section is
    # now empty and stays an honest contract surface for future gaps.
    assert unlinked == {}


def test_the_jobs_section_follows_the_workflows_agent_jobs(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator = get_pipeline_registry(
        runtime, organization_id="org-a"
    ).orchestrator
    orchestrator._restore()
    workflow = orchestrator._workflows[workflow_id]
    gate = next(g for g in workflow.gates if "requirements" in g.name.lower())
    orchestrator.approve_gate(workflow_id, gate.id, "alice")
    orchestrator.advance_pipeline(workflow_id)
    (task,) = orchestrator.list_tasks(workflow_id)
    orchestrator.record_job_started(task.id, "worker-7")
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    jobs_block = body["jobs"]
    assert jobs_block["job_count"] == 1
    (job,) = jobs_block["jobs"]
    assert job["task_id"] == task.id
    assert job["task_type"] == "generate_architecture"
    assert job["role"] == "architect"
    assert job["attempt"] == 1
    assert job["status"] == "running"
    assert job["agent"]["worker_id"] == "worker-7"
    assert job["agent"]["tool"]
    assert job["created_at"]
    assert job["started_at"]
    assert job["finished_at"] is None
    assert job["duration_seconds"] is None
    assert jobs_block["note"]
    assert body["freshness"]["source"].endswith(
        "+ pipeline agent job records (task budgets derived from the same ledger)"
    )


def test_the_jobs_section_never_exposes_usage_or_provenance(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator = get_pipeline_registry(
        runtime, organization_id="org-a"
    ).orchestrator
    orchestrator._restore()
    workflow = orchestrator._workflows[workflow_id]
    gate = next(g for g in workflow.gates if "requirements" in g.name.lower())
    orchestrator.approve_gate(workflow_id, gate.id, "alice")
    orchestrator.advance_pipeline(workflow_id)
    (task,) = orchestrator.list_tasks(workflow_id)
    orchestrator.record_job_failed(task.id, "lint failed", retrying=True)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    assert body["jobs"]["job_count"] == 2
    retried, failed = body["jobs"]["jobs"]
    assert retried["attempt"] == 2
    assert retried["status"] == "queued"
    assert failed["attempt"] == 1
    assert failed["status"] == "failed"
    assert failed["error"] == "lint failed"
    assert failed["finished_at"]
    assert failed["duration_seconds"] is not None
    for job in (failed, retried):
        assert "usage" not in job
        assert "provenance" not in job
        assert "requirements" not in job


def test_the_jobs_section_is_empty_before_any_task_is_created(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    assert body["jobs"]["jobs"] == []
    assert body["jobs"]["job_count"] == 0


def _architecture_task(runtime: DORRuntime, workflow_id: str):
    """Advance the seeded workflow until the architecture task exists."""
    orchestrator = get_pipeline_registry(
        runtime, organization_id="org-a"
    ).orchestrator
    orchestrator._restore()
    workflow = orchestrator._workflows[workflow_id]
    gate = next(g for g in workflow.gates if "requirements" in g.name.lower())
    orchestrator.approve_gate(workflow_id, gate.id, "alice")
    orchestrator.advance_pipeline(workflow_id)
    (task,) = [
        item
        for item in orchestrator.list_tasks(workflow_id)
        if (item.metadata or {}).get("task_type") == "generate_architecture"
    ]
    return orchestrator, task


def _budget_rows(body: dict) -> dict:
    return {row["task_id"]: row for row in body["jobs"]["task_budgets"]}


def test_task_budgets_are_derived_from_declared_task_metadata(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("DOR_TASK_BUDGET_TOKENS", raising=False)
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.metadata["max_total_tokens"] = 4000
    task.result = {"usage": {"input_tokens": 1000, "output_tokens": 500}}
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    row = _budget_rows(body)[task.id]
    assert row["budget_total_tokens"] == 4000
    assert row["budget_source"] == "task"
    assert row["spent_total_tokens"] == 1500
    assert row["utilisation"] == 0.375
    assert row["escalation"] == "none"
    assert row["warning_threshold"] == 0.8
    assert row["critical_threshold"] == 1.0
    assert row["attempt_count"] >= 1


def test_task_budgets_use_the_organization_default_and_escalate(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_TASK_BUDGET_TOKENS", "1500")
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.result = {"usage": {"input_tokens": 750, "output_tokens": 750}}
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    row = _budget_rows(body)[task.id]
    assert row["budget_source"] == "organization_default"
    assert row["budget_total_tokens"] == 1500
    assert row["spent_total_tokens"] == 1500
    assert row["utilisation"] == 1.0
    assert row["escalation"] == "critical"


def test_task_budgets_fail_closed_when_usage_is_incomplete(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_TASK_BUDGET_TOKENS", "1000")
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.result = {"ok": True}  # closed without recorded usage
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    row = _budget_rows(body)[task.id]
    assert row["budget_total_tokens"] == 1000
    assert row["spent_total_tokens"] is None
    assert row["utilisation"] is None
    assert row["escalation"] == "unknown"


def test_task_budgets_are_honest_when_no_budget_is_declared(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("DOR_TASK_BUDGET_TOKENS", raising=False)
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.result = {"usage": {"input_tokens": 10, "output_tokens": 10}}
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    row = _budget_rows(body)[task.id]
    assert row["budget_total_tokens"] is None
    assert row["budget_source"] == "undeclared"
    assert row["spent_total_tokens"] == 20
    assert row["utilisation"] is None
    assert row["escalation"] == "undeclared"


def test_task_budget_alerts_breach_the_fixed_thresholds(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_TASK_BUDGET_TOKENS", "1500")
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.result = {"usage": {"input_tokens": 750, "output_tokens": 750}}
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    budget_alerts = [
        alert for alert in body["alerts"] if alert["component"] == "task_budget"
    ]
    assert budget_alerts
    critical = [alert for alert in budget_alerts if alert["severity"] == "critical"]
    assert critical
    assert critical[0]["observed"] == 1.0
    assert critical[0]["threshold"] == 1.0
    assert str(task.id) in critical[0]["detail"]
    assert body["thresholds"]["task_budget_utilisation_warning"] == 0.8
    assert body["thresholds"]["task_budget_utilisation_critical"] == 1.0


def test_task_budget_alerts_flag_incomplete_usage_as_unknown(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_TASK_BUDGET_TOKENS", "1000")
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.result = {"ok": True}
    orchestrator.handle_task_completion(task)
    client = _client(runtime, "alice")

    body = client.get(
        "/api/v1/execution/alerts", params={"organization_id": "org-a"}
    ).json()

    unknown = [
        alert
        for alert in body["alerts"]
        if alert["component"] == "task_budget" and alert["observed"] is None
    ]
    assert unknown
    assert unknown[0]["severity"] == "warning"
    assert "incomplete usage" in unknown[0]["detail"]


def test_the_workflow_block_carries_the_dod_results(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    (task_row,) = [
        row for row in body["workflow"]["tasks"] if row["task_id"] == task.id
    ]
    assert task_row["task_type"] == "generate_architecture"
    assert task_row["status"] == "PENDING"
    # Not completed yet: the DoD result is honestly unknown, never green.
    assert task_row["dod"] is None

    task.result = {"architecture": {"name": "demo"}}
    orchestrator.handle_task_completion(task)

    body = _correlation(client, workflow_id, "org-a").json()
    (row,) = [
        row for row in body["workflow"]["tasks"] if row["task_id"] == task.id
    ]
    assert row["dod"] == {"passed": True, "failed_items": []}


def test_the_budget_rows_carry_the_hard_stop_flag(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator, task = _architecture_task(runtime, workflow_id)
    task.metadata["max_total_tokens"] = 1000
    orchestrator.record_job_started(task.id, "worker-1")
    orchestrator.record_job_failed(
        task.id,
        "boom",
        retrying=True,
        usage={"input_tokens": 600, "output_tokens": 500},
    )
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    row = _budget_rows(body)[task.id]
    assert row["stopped"] is True
    assert row["escalation"] == "critical"
    assert row["spent_total_tokens"] == 1100
    assert body["workflow"]["tasks"][0]["status"] == "FAILED"


def test_the_limit_rejects_out_of_range_requests(tmp_path, monkeypatch) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    assert _correlation(client, workflow_id, "org-a", limit=0).status_code == 422
    assert _correlation(client, workflow_id, "org-a", limit=501).status_code == 422


def _seed_receipts(runtime: DORRuntime, workflow_id: str) -> None:
    """Seed receipts around the workflow's persisted edge and one edgeless row."""
    from infrastructure.persistence.models import TaskExecutionModel

    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            TaskExecutionModel(
                execution_id="exec-linked",
                organization_id="org-a",
                actor_id="actor-1",
                task_type="code",
                capability_id="pipeline.code",
                payload={"secret": "requirements"},
                status="succeeded",
                result={"ok": True},
                workflow_id=workflow_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            TaskExecutionModel(
                execution_id="exec-edgeless",
                organization_id="org-a",
                actor_id="actor-1",
                task_type="review",
                capability_id="pipeline.review",
                payload={"secret": "requirements"},
                status="running",
                result=None,
                workflow_id=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    with runtime.database.session("org-b") as session:
        session.add(
            TaskExecutionModel(
                execution_id="exec-foreign",
                organization_id="org-b",
                actor_id="bob",
                task_type="code",
                capability_id="pipeline.code",
                payload={"secret": "foreign"},
                status="succeeded",
                result={"ok": True},
                workflow_id=workflow_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def test_receipts_follow_the_workflow_persisted_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_receipts(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    executions = body["receipts"]["executions"]
    by_id = {row["execution_id"]: row for row in executions}
    assert set(by_id) == {"exec-linked"}
    assert by_id["exec-linked"]["task_type"] == "code"
    assert by_id["exec-linked"]["status"] == "succeeded"
    # Redaction: payload and result content are never projected.
    assert all("payload" not in row and "result" not in row for row in executions)
    assert body["receipts"]["receipt_count"] == 1


def test_a_stranger_never_sees_the_workflows_receipts(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_receipts(runtime, workflow_id)
    client = _client(runtime, "bob")

    response = _correlation(client, workflow_id, "org-b")

    assert response.status_code == 404


def _seed_artifacts(runtime: DORRuntime, workflow_id: str) -> None:
    """Seed one workflow-keyed, one edgeless and one foreign acceptance/certificate."""
    from infrastructure.persistence.artifact_acceptance_models import (
        ArtifactAcceptanceModel,
    )
    from infrastructure.persistence.delivery_certificate_models import (
        DeliveryCertificateModel,
    )

    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            ArtifactAcceptanceModel(
                acceptance_id="acc-linked",
                organization_id="org-a",
                repository="owner/repo",
                artifact_set_fingerprint="a" * 64,
                bundle_fingerprint="b" * 64,
                contract_id="artifact-acceptance-contract",
                contract_version="1",
                contract_fingerprint="c" * 64,
                command_id="accept-command",
                workflow_id=workflow_id,
                accepted_by="alice",
                accepted_at=now,
                rationale="",
                manifest_ids=["m-1", "m-2"],
                specs_payload=[{"secret": "specs"}],
                acceptance_payload={"secret": "bundle"},
            )
        )
        session.add(
            ArtifactAcceptanceModel(
                acceptance_id="acc-edgeless",
                organization_id="org-a",
                repository="owner/repo",
                artifact_set_fingerprint="d" * 64,
                bundle_fingerprint="e" * 64,
                contract_id="artifact-acceptance-contract",
                contract_version="1",
                contract_fingerprint="f" * 64,
                command_id="accept-command-edgeless",
                workflow_id=None,
                accepted_by="alice",
                accepted_at=now,
                rationale="",
                manifest_ids=["m-3"],
                specs_payload=[{"secret": "specs"}],
                acceptance_payload={"secret": "bundle"},
            )
        )
        session.add(
            DeliveryCertificateModel(
                certificate_id="cert-linked",
                organization_id="org-a",
                candidate_id="cand-1",
                contract_id="delivery-contract",
                contract_version="1",
                contract_fingerprint="1" * 64,
                result="pass",
                command_id="certify-command",
                workflow_id=workflow_id,
                certified_by="alice",
                certified_at=now,
                reason_codes=["verified"],
                candidate_payload={"secret": "candidate"},
                certificate_payload={"secret": "certificate"},
            )
        )
        session.commit()
    with runtime.database.session("org-b") as session:
        session.add(
            ArtifactAcceptanceModel(
                acceptance_id="acc-foreign",
                organization_id="org-b",
                repository="owner/repo",
                artifact_set_fingerprint="a" * 64,
                bundle_fingerprint="b" * 64,
                contract_id="artifact-acceptance-contract",
                contract_version="1",
                contract_fingerprint="c" * 64,
                command_id="accept-command",
                workflow_id=workflow_id,
                accepted_by="bob",
                accepted_at=now,
                rationale="",
                manifest_ids=["m-1", "m-2"],
                specs_payload=[{"secret": "foreign"}],
                acceptance_payload={"secret": "foreign"},
            )
        )
        session.commit()


def test_artifacts_follow_the_workflow_persisted_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_artifacts(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    acceptances = body["artifacts"]["acceptances"]
    assert [row["acceptance_id"] for row in acceptances] == ["acc-linked"]
    assert acceptances[0]["accepted_by"] == "alice"
    # Redaction: specs and acceptance payloads are never projected.
    assert all(
        "specs_payload" not in row and "acceptance_payload" not in row
        for row in acceptances
    )
    assert body["artifacts"]["acceptance_count"] == 1


def test_certificates_follow_the_workflow_persisted_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_artifacts(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    certificates = body["certificates"]["certificates"]
    assert [row["certificate_id"] for row in certificates] == ["cert-linked"]
    assert certificates[0]["result"] == "pass"
    # Redaction: candidate and certificate payloads are never projected.
    assert all(
        "candidate_payload" not in row and "certificate_payload" not in row
        for row in certificates
    )
    assert body["certificates"]["certificate_count"] == 1


def test_a_stranger_never_sees_the_workflows_artifacts(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_artifacts(runtime, workflow_id)
    client = _client(runtime, "bob")

    response = _correlation(client, workflow_id, "org-b")

    assert response.status_code == 404


def _seed_agent_logs(runtime: DORRuntime, workflow_id: str) -> None:
    """Seed one workflow-keyed and one edgeless agent log entry."""
    from infrastructure.persistence.factory_run_models import FactoryAgentLogModel

    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            FactoryAgentLogModel(
                organization_id="org-a",
                digest="a" * 64,
                content='{"role": "coder", "stream": ["line-1"]}',
                size=38,
                workflow_id=workflow_id,
                created_at=now,
            )
        )
        session.add(
            FactoryAgentLogModel(
                organization_id="org-a",
                digest="b" * 64,
                content='{"role": "coder", "stream": ["line-2"]}',
                size=38,
                workflow_id=None,
                created_at=now,
            )
        )
        session.commit()


def test_agent_logs_follow_the_workflow_persisted_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_agent_logs(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    logs = body["agent_logs"]["logs"]
    assert [row["reference"] for row in logs] == ["sha256:" + "a" * 64]
    assert logs[0]["size"] == 38
    # Redaction: the content-addressed log content itself is never projected.
    assert all("content" not in row for row in logs)
    assert body["agent_logs"]["log_count"] == 1


def test_agent_logs_left_the_unlinked_section_after_the_edge(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    _seed_agent_logs(runtime, workflow_id)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    assert body["unlinked"] == {}


def test_gate_decisions_are_projected_from_the_authoritative_snapshot(
    tmp_path, monkeypatch
) -> None:
    from runtime.pipeline_registry import get_pipeline_registry

    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    orchestrator = get_pipeline_registry(runtime, organization_id="org-a").orchestrator
    workflow = orchestrator._workflows[workflow_id]
    gate = workflow.gates[0]
    orchestrator.approve_gate(workflow_id, gate.id, "alice", "approved")
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    decisions = body["decisions"]
    assert decisions["gate_count"] == len(workflow.gates)
    by_gate = {row["gate_id"]: row for row in decisions["gates"]}
    assert by_gate[gate.id]["decision"] == "approved"
    assert by_gate[gate.id]["approver"] == "alice"
    # Regular decisions carry no timestamp in the snapshot: honestly null.
    assert by_gate[gate.id]["decided_at"] is None
    # Gates without any decision read pending, never guessed.
    pending = [row for row in decisions["gates"] if row["decision"] == "pending"]
    assert len(pending) == len(workflow.gates) - 1
    assert all(row["approver"] is None and row["round"] is None for row in pending)


def test_decisions_left_the_unlinked_section_as_a_snapshot_projection(
    tmp_path, monkeypatch
) -> None:
    runtime, workflow_id = _chain(tmp_path, monkeypatch)
    client = _client(runtime, "alice")

    body = _correlation(client, workflow_id, "org-a").json()

    assert body["unlinked"] == {}
    assert body["decisions"]["gate_count"] > 0
    assert body["decisions"]["note"]
