"""WQ-107 orchestrator stop control for Work Queue v0.

Stop is an orchestrator authority, separate from worker execution and review.
Cancellation is allowed while a unit has not yet reached a terminal review
verdict (APPROVED) or terminal failure (FAILED), and is refused while review
owns the artifact decision (AWAITING_REVIEW).  Cancellation is atomic, never
recycled into PENDING by any claimant, clears any worker lease, and preserves
append-only history for audit.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlalchemy import null, update

from domain.work_queue import WorkUnit, WorkUnitState
from infrastructure.persistence.database import apply_tenant_context
from infrastructure.persistence.work_queue_models import WorkUnitModel
from infrastructure.persistence.work_queue_repository import WorkUnitRepository


class WorkQueueStopError(RuntimeError):
    """Raised when stop control is misused."""


_CANCELLABLE = frozenset(
    {
        WorkUnitState.PENDING,
        WorkUnitState.READY,
        WorkUnitState.CLAIMED,
        WorkUnitState.REJECTED,
    }
)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    return value.astimezone(timezone.utc)


class WorkQueueStopService:
    """Organization-scoped orchestrator stop authority."""

    def __init__(
        self,
        session_factory,
        *,
        organization_id: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(organization_id, str):
            raise ValueError("organization_id must be text")
        organization_id = organization_id.strip()
        if not organization_id or len(organization_id) > 128:
            raise ValueError("organization_id must contain 1-128 characters")
        self.session_factory = session_factory
        self.organization_id = organization_id
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def cancel(
        self,
        work_unit_id: str,
        *,
        actor_id: str,
        reason: str,
    ) -> Optional[WorkUnit]:
        """Cancel a work unit, releasing any claim and lease.

        Returns the cancelled WorkUnit, or ``None`` when the unit is unknown,
        already in a non-cancellable state, or lost a state race.
        """
        self._identity(work_unit_id, "work_unit_id")
        self._identity(actor_id, "actor_id")
        if not isinstance(reason, str) or not reason.strip():
            raise WorkQueueStopError("cancel reason must be non-empty")

        with self.session_factory() as session:
            apply_tenant_context(session, self.organization_id)
            model = session.get(WorkUnitModel, (self.organization_id, work_unit_id))
            if model is None:
                return None
            candidate = WorkUnitRepository._from_model(model)
            if candidate.state not in _CANCELLABLE:
                return None

            now = _utc(self.clock())
            cancelled = replace(
                candidate,
                state=WorkUnitState.CANCELLED,
                claimed_by=None,
                lease=None,
                updated_at=now,
            )
            result = session.execute(
                update(WorkUnitModel)
                .where(
                    WorkUnitModel.organization_id == self.organization_id,
                    WorkUnitModel.work_unit_id == work_unit_id,
                    WorkUnitModel.state == candidate.state.name,
                    WorkUnitModel.updated_at == model.updated_at,
                )
                .values(
                    state=WorkUnitState.CANCELLED.name,
                    claimed_by=null(),
                    lease=null(),
                    updated_at=now,
                )
            )
            if result.rowcount != 1:
                session.rollback()
                return None
            WorkUnitRepository(session).append_revision(self.organization_id, cancelled)
            session.commit()
            return cancelled

    @staticmethod
    def _identity(value: str, field_name: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must be non-empty")


__all__ = ["WorkQueueStopError", "WorkQueueStopService"]
