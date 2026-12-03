"""WQ-107: orchestrator stop control lifecycle tests."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from domain.capability import Capability, CapabilityLevel
from domain.work_queue import ImmutableVersionRef, WorkUnit, WorkUnitState, WorkerLease
from infrastructure.persistence.models import Base
from infrastructure.persistence.work_queue_repository import WorkUnitRepository
from infrastructure.runtime.work_queue import WorkQueueClaimService
from infrastructure.runtime.work_queue_stop import WorkQueueStopError, WorkQueueStopService


ORG = "org-stop"
NOW = datetime(2030, 1, 1, 13, 0, tzinfo=timezone.utc)
ARTIFACT = ImmutableVersionRef(kind="git_commit", value="artifact-v1")


def capability() -> Capability:
    return Capability(
        id="capability.python",
        name="Python Developer",
        level=CapabilityLevel.EXPERT,
        used_by=["worker-a", "worker-b"],
    )


def factory_for(url: str, **connect_args):
    engine = create_engine(url, future=True, connect_args=connect_args)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)


def add_unit(
    session_factory,
    *,
    state=WorkUnitState.PENDING,
    work_unit_id="wu-stop",
    claimed_by=None,
    lease=None,
) -> None:
    artifact_states = (WorkUnitState.AWAITING_REVIEW, WorkUnitState.REJECTED)
    unit = WorkUnit(
        id=work_unit_id,
        title=work_unit_id,
        required_capability=capability(),
        state=state,
        delivered_artifact_version=ARTIFACT if state in artifact_states else None,
        claimed_by=claimed_by,
        lease=lease,
        previous_worker="worker-a" if state is WorkUnitState.REJECTED else None,
    )
    with session_factory() as session:
        WorkUnitRepository(session).add(ORG, unit)
        session.commit()


def get_unit(session_factory, work_unit_id="wu-stop"):
    with session_factory() as session:
        return WorkUnitRepository(session).get(ORG, work_unit_id)


def history(session_factory, work_unit_id="wu-stop"):
    with session_factory() as session:
        return WorkUnitRepository(session).list_history(ORG, work_unit_id)


def stop_service(session_factory):
    return WorkQueueStopService(
        session_factory,
        organization_id=ORG,
        clock=lambda: NOW,
    )


def test_cancel_from_pending_state() -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf)

    cancelled = stop_service(sf).cancel(
        "wu-stop", actor_id="orchestrator-1", reason="scope change"
    )

    assert cancelled is not None
    assert cancelled.state is WorkUnitState.CANCELLED
    persisted = get_unit(sf)
    assert persisted.state is WorkUnitState.CANCELLED
    assert len(history(sf)) == 2
    assert history(sf)[-1].state is WorkUnitState.CANCELLED


def test_cancel_from_claimed_releases_lease_and_claim() -> None:
    sf = factory_for("sqlite:///:memory:")
    lease = WorkerLease(
        lease_id="lease-1",
        worker_id="worker-a",
        claimed_at=NOW,
        expires_at=NOW + timedelta(seconds=60),
    )
    add_unit(sf, state=WorkUnitState.CLAIMED, claimed_by="worker-a", lease=lease)

    cancelled = stop_service(sf).cancel(
        "wu-stop", actor_id="orchestrator-1", reason="stop the bot"
    )

    assert cancelled is not None
    assert cancelled.state is WorkUnitState.CANCELLED
    assert cancelled.claimed_by is None
    assert cancelled.lease is None
    persisted = get_unit(sf)
    assert persisted.state is WorkUnitState.CANCELLED
    assert persisted.claimed_by is None
    assert persisted.lease is None
    assert len(history(sf)) == 2


@pytest.mark.parametrize("state", [WorkUnitState.READY, WorkUnitState.REJECTED])
def test_cancel_from_other_cancellable_states(state) -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf, state=state)

    cancelled = stop_service(sf).cancel(
        "wu-stop", actor_id="orchestrator-1", reason="stop"
    )

    assert cancelled is not None
    assert cancelled.state is WorkUnitState.CANCELLED
    assert get_unit(sf).state is WorkUnitState.CANCELLED


@pytest.mark.parametrize(
    "state",
    [
        WorkUnitState.AWAITING_REVIEW,
        WorkUnitState.APPROVED,
        WorkUnitState.FAILED,
    ],
)
def test_cancel_is_refused_from_review_and_terminal_states(state) -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf, state=state)

    assert (
        stop_service(sf).cancel("wu-stop", actor_id="orchestrator-1", reason="stop")
        is None
    )
    assert get_unit(sf).state is state
    assert len(history(sf)) == 1


def test_cancelled_unit_cannot_be_cancelled_again() -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf)
    svc = stop_service(sf)
    assert svc.cancel("wu-stop", actor_id="o-1", reason="first") is not None

    assert svc.cancel("wu-stop", actor_id="o-2", reason="second") is None
    assert len(history(sf)) == 2


def test_cancel_unknown_work_unit_returns_none() -> None:
    sf = factory_for("sqlite:///:memory:")

    assert (
        stop_service(sf).cancel("wu-ghost", actor_id="o-1", reason="stop") is None
    )


def test_cancel_requires_non_empty_reason() -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf)

    with pytest.raises(WorkQueueStopError):
        stop_service(sf).cancel("wu-stop", actor_id="o-1", reason="   ")
    assert get_unit(sf).state is WorkUnitState.PENDING


def test_cancelled_unit_can_never_be_claimed_afterwards() -> None:
    sf = factory_for("sqlite:///:memory:")
    add_unit(sf, state=WorkUnitState.PENDING)
    stop_service(sf).cancel("wu-stop", actor_id="o-1", reason="stop")

    claim = WorkQueueClaimService(sf, organization_id=ORG).claim_ready(
        "wu-stop", "worker-a", [capability()]
    )

    assert claim is None
    assert get_unit(sf).state is WorkUnitState.CANCELLED


def test_ten_concurrent_cancellations_elect_exactly_one_owner(tmp_path) -> None:
    db_path = tmp_path / "stop-race.sqlite"
    sf = factory_for(
        f"sqlite:///{db_path}",
        check_same_thread=False,
        timeout=30,
    )
    add_unit(sf, work_unit_id="wu-race")
    barrier = threading.Barrier(10)

    def attempt(index: int):
        barrier.wait(timeout=10)
        return stop_service(sf).cancel("wu-race", actor_id=f"o-{index}", reason="stop")

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(attempt, index) for index in range(10)]
        results = [future.result(timeout=30) for future in futures]

    winners = [item for item in results if item is not None]
    assert len(winners) == 1
    assert winners[0].state is WorkUnitState.CANCELLED
    assert get_unit(sf, "wu-race").state is WorkUnitState.CANCELLED
    assert len(history(sf, "wu-race")) == 2
