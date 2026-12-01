from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from infrastructure.persistence.factory_run_models import (
    FactoryIncidentModel,
    FactoryIncidentTransitionModel,
)
from infrastructure.persistence.factory_run_store import FactoryRunStore
from infrastructure.persistence.models import Base


def _store():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    return FactoryRunStore(factory), factory


def _manifest(*, status="failed", execution_id="execution-1"):
    return {
        "schema_version": 1,
        "receipt_id": f"receipt-{execution_id}",
        "execution_id": execution_id,
        "milestone_id": "milestone-1",
        "requested_actor_id": "owner-1",
        "stage": "full_suite",
        "candidate": {
            "commit_sha": "1" * 40,
            "tree_sha": "2" * 40,
            "commit_sha_after": "1" * 40,
            "tree_sha_after": "2" * 40,
            "working_tree_sha256_before": "3" * 64,
            "working_tree_sha256_after": "3" * 64,
            "unchanged": True,
        },
        "runner": {"id": "dor-milestone-suite/1", "sandbox": "bubblewrap"},
        "command": ["python", "-m", "pytest", "-q"],
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": "2026-12-01T10:00:10+00:00",
        "timeout_seconds": 3600,
        "status": status,
        "exit_code": 1 if status == "failed" else 0,
        "output_sha256": "4" * 64,
        "output_bytes": 123,
        "ignored": [],
    }


def test_failed_receipt_creates_one_candidate_bound_incident_and_transition():
    store, factory = _store()
    store.create_milestone("org-1", {"milestone_id": "milestone-1"})

    manifest = _manifest()
    receipt = store.append_execution_receipt("org-1", "worker-a", manifest)
    replay = store.append_execution_receipt("org-1", "worker-a", manifest)

    assert replay == receipt
    incidents = store.list_incidents("org-1")
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident["execution_id"] == manifest["execution_id"]
    assert incident["receipt_id"] == receipt["receipt_id"]
    assert incident["candidate_commit_sha"] == manifest["candidate"]["commit_sha"]
    assert incident["candidate_tree_sha"] == manifest["candidate"]["tree_sha"]
    assert incident["receipt_manifest_sha256"] == receipt["manifest_sha256"]
    assert incident["status"] == "detected"
    assert incident["revision"] == 1

    with factory() as session:
        transitions = session.scalars(
            select(FactoryIncidentTransitionModel).where(
                FactoryIncidentTransitionModel.organization_id == "org-1",
                FactoryIncidentTransitionModel.incident_id == incident["incident_id"],
            )
        ).all()
        assert len(transitions) == 1
        assert transitions[0].from_status is None
        assert transitions[0].to_status == "detected"
        assert transitions[0].actor == "worker-a"


def test_incident_is_tenant_scoped_and_can_be_filtered_by_milestone():
    store, _ = _store()
    store.create_milestone("org-1", {"milestone_id": "milestone-1"})
    store.append_execution_receipt("org-1", "worker-a", _manifest())

    assert len(store.list_incidents("org-1", milestone_id="milestone-1")) == 1
    assert store.list_incidents("org-1", milestone_id="other-milestone") == []
    assert store.list_incidents("org-2") == []


def test_passed_receipt_does_not_create_incident():
    store, _ = _store()
    store.create_milestone("org-1", {"milestone_id": "milestone-1"})
    store.append_execution_receipt(
        "org-1", "worker-a", _manifest(status="passed")
    )
    assert store.list_incidents("org-1") == []
