"""Tenant-scoped storage of project requirement versions (decision 49)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from domain.requirement_versions import (
    APPROVED,
    DRAFT,
    OPEN,
    REJECTED,
    SOURCES,
    SUBMITTED,
    SUPERSEDED,
    RequirementVersionError,
    diff,
)
from domain.requirements_provenance import requirements_fingerprint
from domain.requirements_readiness import RequirementsNotReady, assess

from .database import apply_tenant_context
from .factory_run_models import RequirementVersionModel


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _row(row: RequirementVersionModel, *, spec: bool = True) -> dict[str, Any]:
    result = {
        "project_id": row.project_id,
        "version": row.version,
        "status": row.status,
        "based_on": row.based_on,
        "source": row.source,
        "change_request": row.change_request,
        "fingerprint": row.fingerprint,
        "readiness": row.readiness,
        "ready": bool((row.readiness or {}).get("ready")),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "submitted_by": row.submitted_by,
        "submitted_at": _iso(row.submitted_at),
        "decided_by": row.decided_by,
        "decided_at": _iso(row.decided_at),
        "decision_note": row.decision_note,
    }
    if spec:
        result["spec"] = row.spec
    return result


class RequirementVersionStore:
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    def _get(self, session, organization_id: str, project_id: str, version: int):
        row = session.get(RequirementVersionModel, (organization_id, project_id, int(version)))
        if row is None:
            raise RequirementVersionError(f"kravversion {version} findes ikke for projektet")
        return row

    def list(self, organization_id: str, project_id: str) -> list[dict[str, Any]]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(RequirementVersionModel)
                .where(
                    RequirementVersionModel.organization_id == organization_id,
                    RequirementVersionModel.project_id == project_id,
                )
                .order_by(RequirementVersionModel.version.desc())
            ).all()
            return [_row(r, spec=False) for r in rows]

    def get(self, organization_id: str, project_id: str, version: int) -> dict[str, Any]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = self._get(session, organization_id, project_id, version)
            result = _row(row)
            if row.based_on:
                base = self._get(session, organization_id, project_id, row.based_on)
                result["diff"] = diff(base.spec, row.spec)
            else:
                result["diff"] = diff(None, row.spec)
            return result

    def baseline(self, organization_id: str, project_id: str) -> dict[str, Any] | None:
        """The project's approved baseline, or None."""
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.scalars(
                select(RequirementVersionModel).where(
                    RequirementVersionModel.organization_id == organization_id,
                    RequirementVersionModel.project_id == project_id,
                    RequirementVersionModel.status == APPROVED,
                )
            ).first()
            return _row(row) if row else None

    def create(
        self,
        organization_id: str,
        project_id: str,
        spec: Mapping[str, Any],
        *,
        actor: str,
        source: str = "upload",
        change_request: str | None = None,
    ) -> dict[str, Any]:
        """A new draft, based on the current baseline if there is one."""
        if source not in SOURCES:
            raise RequirementVersionError(f"ukendt kilde {source!r}")
        spec = dict(spec)
        now = _now()
        try:
            with self._sessions() as session, session.begin():
                apply_tenant_context(session, organization_id)
                rows = session.scalars(
                    select(RequirementVersionModel).where(
                        RequirementVersionModel.organization_id == organization_id,
                        RequirementVersionModel.project_id == project_id,
                    )
                ).all()
                open_version = next((r for r in rows if r.status in OPEN), None)
                if open_version is not None:
                    raise RequirementVersionError(
                        f"version {open_version.version} er stadig åben ({open_version.status}); "
                        "ret den, eller få den afgjort først"
                    )
                baseline = next((r for r in rows if r.status == APPROVED), None)
                number = 1 + max((r.version for r in rows), default=0)
                row = RequirementVersionModel(
                    organization_id=organization_id,
                    project_id=project_id,
                    version=number,
                    status=DRAFT,
                    based_on=baseline.version if baseline else None,
                    source=source,
                    change_request=change_request,
                    spec=spec,
                    fingerprint=requirements_fingerprint(spec),
                    readiness=assess(spec),
                    created_by=actor,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                result = _row(row)
        except IntegrityError as exc:
            raise RequirementVersionError("en anden version blev oprettet samtidig; prøv igen") from exc
        return result

    def _change(self, organization_id: str, project_id: str, version: int, apply) -> dict[str, Any]:
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = self._get(session, organization_id, project_id, version)
            apply(session, row)
            row.updated_at = _now()
            session.flush()
            return _row(row)

    def edit(self, organization_id: str, project_id: str, version: int, spec: Mapping[str, Any], *, actor: str) -> dict[str, Any]:
        def apply(session, row):
            if row.status != DRAFT:
                raise RequirementVersionError(
                    f"version {row.version} er {row.status} og kan ikke ændres; kun en kladde kan"
                )
            row.spec = dict(spec)
            row.fingerprint = requirements_fingerprint(row.spec)
            row.readiness = assess(row.spec)

        return self._change(organization_id, project_id, version, apply)

    def submit(self, organization_id: str, project_id: str, version: int, *, actor: str) -> dict[str, Any]:
        def apply(session, row):
            if row.status != DRAFT:
                raise RequirementVersionError(f"version {row.version} er {row.status}, ikke en kladde")
            row.status = SUBMITTED
            row.submitted_by, row.submitted_at = actor, _now()

        return self._change(organization_id, project_id, version, apply)

    def reopen(self, organization_id: str, project_id: str, version: int, *, actor: str) -> dict[str, Any]:
        def apply(session, row):
            if row.status != SUBMITTED:
                raise RequirementVersionError(f"version {row.version} er {row.status}, ikke indsendt")
            row.status = DRAFT
            row.submitted_by = row.submitted_at = None

        return self._change(organization_id, project_id, version, apply)

    def decide(
        self,
        organization_id: str,
        project_id: str,
        version: int,
        decision: str,
        *,
        board: str,
        note: str = "",
    ) -> dict[str, Any]:
        """The board's decision; an approval needs a spec the validator finds ready."""
        if decision not in (APPROVED, REJECTED):
            raise RequirementVersionError("beslutningen er approved eller rejected")

        def apply(session, row):
            if row.status != SUBMITTED:
                raise RequirementVersionError(
                    f"version {row.version} er {row.status}; kun en indsendt version afgøres"
                )
            if decision == APPROVED:
                readiness = assess(row.spec)  # the validator as it is now
                row.readiness = readiness
                if not readiness["ready"]:
                    raise RequirementsNotReady(readiness)
                previous = session.scalars(
                    select(RequirementVersionModel).where(
                        RequirementVersionModel.organization_id == organization_id,
                        RequirementVersionModel.project_id == project_id,
                        RequirementVersionModel.status == APPROVED,
                    )
                ).all()
                for old in previous:
                    old.status = SUPERSEDED
            row.status = decision
            row.decided_by, row.decided_at = board, _now()
            row.decision_note = note or None
            # The change requests in this version are settled with it.
            from .change_request_store import settle_for_version

            settle_for_version(session, organization_id, project_id, row.version, decision)

        return self._change(organization_id, project_id, version, apply)
