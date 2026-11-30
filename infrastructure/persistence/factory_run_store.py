"""Tenant-scoped storage for factory runs (milestones, events, agent logs)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .database import apply_tenant_context
from .factory_run_models import (
    FactoryAgentLogModel,
    FactoryEventModel,
    FactoryMilestoneModel,
)

#: Kept per event; longer text (test output, tracebacks) is cut with a marker.
MAX_EVENT_BYTES = 64 * 1024
MAX_AGENT_LOG_BYTES = 32 * 1024 * 1024
LEVELS = ("debug", "info", "warning", "error")


class FactoryRunError(RuntimeError):
    pass


class FactoryRunNotFound(FactoryRunError):
    pass


class FactoryRunConflict(FactoryRunError):
    """The milestone changed since it was read, or a log digest is taken."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return _aware(value).isoformat()


class FactoryRunStore:
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    # ---------------------------------------------------------------- #
    # Milestones
    # ---------------------------------------------------------------- #
    def list_milestones(self, organization_id: str) -> list[dict[str, Any]]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(FactoryMilestoneModel)
                .where(FactoryMilestoneModel.organization_id == organization_id)
                .order_by(FactoryMilestoneModel.updated_at.desc())
            ).all()
            return [
                {
                    "milestone_id": r.milestone_id,
                    "status": r.status,
                    "revision": r.revision,
                    "created_at": _iso(r.created_at),
                    "updated_at": _iso(r.updated_at),
                }
                for r in rows
            ]

    def get_milestone(self, organization_id: str, milestone_id: str) -> dict[str, Any]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(FactoryMilestoneModel, (organization_id, milestone_id))
            if row is None:
                raise FactoryRunNotFound(f"no milestone {milestone_id}")
            return dict(row.state)

    def create_milestone(
        self, organization_id: str, state: Mapping[str, Any]
    ) -> dict[str, Any]:
        document = self._document(organization_id, state, revision=1)
        now = _now()
        try:
            with self._sessions() as session, session.begin():
                apply_tenant_context(session, organization_id)
                session.add(
                    FactoryMilestoneModel(
                        organization_id=organization_id,
                        milestone_id=document["milestone_id"],
                        status=str(document.get("status") or "unknown"),
                        revision=1,
                        state=document,
                        created_at=now,
                        updated_at=now,
                    )
                )
        except IntegrityError as exc:
            raise FactoryRunConflict(
                f"milestone {document['milestone_id']} already exists"
            ) from exc
        return document

    def put_milestone(
        self, organization_id: str, state: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Replace the state if its revision is the stored one; returns revision + 1."""
        revision = state.get("revision")
        if type(revision) is not int:
            raise FactoryRunError("a milestone update carries the revision it read")
        document = self._document(organization_id, state, revision=revision + 1)
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryMilestoneModel,
                (organization_id, document["milestone_id"]),
                with_for_update=True,
            )
            if row is None:
                raise FactoryRunNotFound(f"no milestone {document['milestone_id']}")
            if row.revision != revision:
                raise FactoryRunConflict("milestone state changed concurrently")
            row.state = document
            row.revision = revision + 1
            row.status = str(document.get("status") or row.status)
            row.updated_at = _now()
        return document

    @staticmethod
    def _document(
        organization_id: str, state: Mapping[str, Any], *, revision: int
    ) -> dict[str, Any]:
        milestone_id = str(state.get("milestone_id") or "")
        if not milestone_id or "/" in milestone_id or len(milestone_id) > 128:
            raise FactoryRunError("invalid milestone id")
        if state.get("organization_id") not in (None, organization_id):
            raise FactoryRunError("a milestone cannot change organization")
        document = json.loads(json.dumps(dict(state), default=str))
        document.update(organization_id=organization_id, revision=revision)
        return document

    # ---------------------------------------------------------------- #
    # Events
    # ---------------------------------------------------------------- #
    def append_events(
        self,
        organization_id: str,
        source: str,
        events: Sequence[Mapping[str, Any]],
    ) -> list[int]:
        now = _now()
        rows = [self._event_row(organization_id, source, e, now) for e in events]
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            session.add_all(rows)
            session.flush()
            return [r.event_id for r in rows]

    @staticmethod
    def _event_row(
        organization_id: str,
        source: str,
        event: Mapping[str, Any],
        now: datetime,
    ) -> FactoryEventModel:
        milestone_id = str(event.get("milestone_id") or "")
        kind = str(event.get("kind") or "")
        if not milestone_id or not kind or len(kind) > 64:
            raise FactoryRunError("an event names its milestone and kind")
        level = str(event.get("level") or "info")
        if level not in LEVELS:
            raise FactoryRunError(f"event level must be one of {LEVELS}")
        occurred = event.get("at")
        try:
            occurred_at = (
                _aware(datetime.fromisoformat(str(occurred))) if occurred else now
            )
        except ValueError as exc:
            raise FactoryRunError("event time is not ISO 8601") from exc
        sprint = event.get("sprint")
        data = json.loads(json.dumps(dict(event.get("data") or {}), default=str))
        encoded = json.dumps(data)
        if len(encoded.encode()) > MAX_EVENT_BYTES:
            data = {
                "truncated": True,
                "excerpt": encoded[: MAX_EVENT_BYTES // 2],
            }
        return FactoryEventModel(
            organization_id=organization_id,
            milestone_id=milestone_id,
            occurred_at=occurred_at,
            recorded_at=now,
            source=source[:128],
            kind=kind,
            level=level,
            sprint=int(sprint) if sprint is not None else None,
            package_id=(str(event["package"])[:128] if event.get("package") else None),
            role=(str(event["role"])[:64] if event.get("role") else None),
            message=str(event.get("message") or "")[:4000],
            data=data,
        )

    def list_events(
        self,
        organization_id: str,
        milestone_id: str,
        *,
        after_id: int = 0,
        limit: int = 500,
        package_id: str | None = None,
        level: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 2000))
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            query = (
                select(FactoryEventModel)
                .where(
                    FactoryEventModel.organization_id == organization_id,
                    FactoryEventModel.milestone_id == milestone_id,
                    FactoryEventModel.event_id > int(after_id),
                )
                .order_by(FactoryEventModel.event_id)
                .limit(limit)
            )
            if package_id:
                query = query.where(FactoryEventModel.package_id == package_id)
            if level:
                query = query.where(
                    FactoryEventModel.level.in_(LEVELS[LEVELS.index(level) :])
                )
            return [
                {
                    "event_id": r.event_id,
                    "milestone_id": r.milestone_id,
                    "at": _iso(r.occurred_at),
                    "source": r.source,
                    "kind": r.kind,
                    "level": r.level,
                    "sprint": r.sprint,
                    "package": r.package_id,
                    "role": r.role,
                    "message": r.message,
                    "data": r.data,
                }
                for r in session.scalars(query).all()
            ]

    # ---------------------------------------------------------------- #
    # Agent logs
    # ---------------------------------------------------------------- #
    def put_agent_log(self, organization_id: str, digest: str, content: str) -> str:
        data = content.encode("utf-8")
        if len(data) > MAX_AGENT_LOG_BYTES:
            raise FactoryRunError("agent log entry is too large")
        if hashlib.sha256(data).hexdigest() != digest:
            raise FactoryRunError("agent log content does not match its digest")
        try:
            with self._sessions() as session, session.begin():
                apply_tenant_context(session, organization_id)
                if session.get(FactoryAgentLogModel, (organization_id, digest)):
                    return f"sha256:{digest}"
                session.add(
                    FactoryAgentLogModel(
                        organization_id=organization_id,
                        digest=digest,
                        content=content,
                        size=len(data),
                        created_at=_now(),
                    )
                )
        except IntegrityError:
            pass  # the same content written concurrently: content-addressed
        return f"sha256:{digest}"

    def get_agent_log(self, organization_id: str, digest: str) -> str:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(FactoryAgentLogModel, (organization_id, digest))
            if row is None:
                raise FactoryRunNotFound(f"agent log sha256:{digest} not found")
            if hashlib.sha256(row.content.encode("utf-8")).hexdigest() != digest:
                raise FactoryRunError(f"agent log sha256:{digest} does not match")
            return row.content
