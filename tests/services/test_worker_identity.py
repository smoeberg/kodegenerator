import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session, sessionmaker

from infrastructure.persistence.models import Base
from infrastructure.persistence.worker_identity_models import WorkerServiceIdentityModel
from services.worker_identity import WorkerIdentityError, WorkerIdentityStore


def _store() -> tuple[WorkerIdentityStore, sessionmaker[Session]]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[WorkerServiceIdentityModel.__table__])
    sessions = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
    return WorkerIdentityStore(sessions), sessions


def test_authentication_returns_tenant_bound_capabilities() -> None:
    store, _ = _store()
    store.provision(
        organization_id="org-1",
        service_id="factory-worker",
        credential="a" * 32,
        capabilities=("pipeline.code", "pipeline.tests"),
    )

    principal = store.authenticate(
        organization_id="org-1",
        service_id="factory-worker",
        instance_id="container-1",
        credential="a" * 32,
    )

    assert principal.worker_id == "factory-worker@container-1"
    assert principal.capabilities == ("pipeline.code", "pipeline.tests")


@pytest.mark.parametrize(
    "organization,credential", [("org-2", "a" * 32), ("org-1", "b" * 32)]
)
def test_authentication_fails_closed(organization: str, credential: str) -> None:
    store, _ = _store()
    store.provision(
        organization_id="org-1",
        service_id="worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with pytest.raises(WorkerIdentityError, match="authentication failed"):
        store.authenticate(
            organization_id=organization,
            service_id="worker",
            instance_id="container-1",
            credential=credential,
        )


def test_disabled_identity_is_rejected_on_revalidation() -> None:
    store, sessions = _store()
    store.provision(
        organization_id="org-1",
        service_id="worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with sessions() as session:
        session.execute(update(WorkerServiceIdentityModel).values(disabled=True))
        session.commit()
    with pytest.raises(WorkerIdentityError):
        store.authenticate(
            organization_id="org-1",
            service_id="worker",
            instance_id="container-1",
            credential="a" * 32,
        )


def test_heartbeat_persists_the_reporting_instance() -> None:
    store, sessions = _store()
    store.provision(
        organization_id="org-1",
        service_id="factory-worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )

    seen = store.record_heartbeat(
        organization_id="org-1",
        service_id="factory-worker",
        instance_id="container-1",
    )

    assert seen.tzinfo is not None
    with sessions() as session:
        row = session.get(
            WorkerServiceIdentityModel, ("org-1", "factory-worker")
        )
        assert row.last_instance_id == "container-1"
        assert row.last_seen_at is not None


def test_heartbeat_updates_the_instance_on_worker_restart() -> None:
    store, sessions = _store()
    store.provision(
        organization_id="org-1",
        service_id="factory-worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    store.record_heartbeat(
        organization_id="org-1",
        service_id="factory-worker",
        instance_id="container-1",
    )

    store.record_heartbeat(
        organization_id="org-1",
        service_id="factory-worker",
        instance_id="container-2",
    )

    with sessions() as session:
        row = session.get(
            WorkerServiceIdentityModel, ("org-1", "factory-worker")
        )
        assert row.last_instance_id == "container-2"


def test_heartbeat_only_touches_liveness_not_identity_state() -> None:
    store, sessions = _store()
    store.provision(
        organization_id="org-1",
        service_id="factory-worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with sessions() as session:
        row = session.get(
            WorkerServiceIdentityModel, ("org-1", "factory-worker")
        )
        updated_before = row.updated_at

    store.record_heartbeat(
        organization_id="org-1",
        service_id="factory-worker",
        instance_id="container-1",
    )

    with sessions() as session:
        row = session.get(
            WorkerServiceIdentityModel, ("org-1", "factory-worker")
        )
        assert row.updated_at == updated_before
        assert row.credential_version == 1


@pytest.mark.parametrize("organization,service", [("org-2", "worker"), ("org-1", "other")])
def test_heartbeat_fails_closed_on_unknown_identity(
    organization: str, service: str
) -> None:
    store, _ = _store()
    store.provision(
        organization_id="org-1",
        service_id="worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with pytest.raises(WorkerIdentityError):
        store.record_heartbeat(
            organization_id=organization,
            service_id=service,
            instance_id="container-1",
        )


def test_heartbeat_rejects_an_invalid_instance_identity() -> None:
    store, _ = _store()
    store.provision(
        organization_id="org-1",
        service_id="worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with pytest.raises(WorkerIdentityError, match="instance identity is invalid"):
        store.record_heartbeat(
            organization_id="org-1",
            service_id="worker",
            instance_id="bad id with spaces",
        )


def test_disabled_identity_refuses_heartbeat() -> None:
    store, sessions = _store()
    store.provision(
        organization_id="org-1",
        service_id="worker",
        credential="a" * 32,
        capabilities=("pipeline.code",),
    )
    with sessions() as session:
        session.execute(update(WorkerServiceIdentityModel).values(disabled=True))
        session.commit()
    with pytest.raises(WorkerIdentityError, match="not active"):
        store.record_heartbeat(
            organization_id="org-1",
            service_id="worker",
            instance_id="container-1",
        )
