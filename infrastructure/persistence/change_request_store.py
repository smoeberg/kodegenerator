"""Tenant-scoped change requests of project requirements (decisions 44, 49).

A request is ``received`` (from DOR or from Redmine's change-request
tracker). The board either rejects it, or takes it in: it then belongs to
the project's open draft version (``in_version``), created from the baseline
if there is none. When that version is approved the request is ``approved``;
if the version is rejected, the request is ``received`` again, so nothing
asked for is lost.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from domain.requirement_versions import DRAFT, OPEN, RequirementVersionError

from .database import apply_tenant_context
from .factory_run_models import ChangeRequestModel, RequirementVersionModel

RECEIVED = "received"
IN_VERSION = "in_version"
APPROVED = "approved"
REJECTED = "rejected"
SOURCES = ("dor", "redmine")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _row(row: ChangeRequestModel) -> dict[str, Any]:
    return {
        "request_id": row.request_id,
        "project_id": row.project_id,
        "title": row.title,
        "description": row.description,
        "source": row.source,
        "external_ref": row.external_ref,
        "status": row.status,
        "requirement_version": row.requirement_version,
        "requested_by": row.requested_by,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "decided_by": row.decided_by,
        "decision_note": row.decision_note,
        "reported": row.reported,
    }


def settle_for_version(session, organization_id: str, project_id: str, version: int, outcome: str) -> None:
    """Called in the same transaction as the board's decision on a version."""
    rows = session.scalars(
        select(ChangeRequestModel).where(
            ChangeRequestModel.organization_id == organization_id,
            ChangeRequestModel.project_id == project_id,
            ChangeRequestModel.requirement_version == version,
            ChangeRequestModel.status == IN_VERSION,
        )
    ).all()
    for row in rows:
        if outcome == "approved":
            row.status = APPROVED
            row.decision_note = f"Indarbejdet i kravversion {version}, nu projektets baseline"
        else:
            row.status = RECEIVED
            row.requirement_version = None
            row.decision_note = f"Kravversion {version} blev afvist; ændringen venter igen"
        row.updated_at = _now()


class ChangeRequestStore:
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    def list(self, organization_id: str, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            query = select(ChangeRequestModel).where(
                ChangeRequestModel.organization_id == organization_id
            )
            if project_id is not None:
                query = query.where(ChangeRequestModel.project_id == project_id)
            rows = session.scalars(query.order_by(ChangeRequestModel.created_at.desc())).all()
            return [_row(r) for r in rows]

    def create(
        self,
        organization_id: str,
        project_id: str,
        *,
        title: str,
        description: str,
        actor: str,
        source: str = "dor",
        external_ref: str | None = None,
    ) -> dict[str, Any]:
        """Receive a request; one from Redmine is received once per issue."""
        if source not in SOURCES:
            raise RequirementVersionError(f"ukendt kilde {source!r}")
        title = " ".join(str(title or "").split())[:255]
        if not title:
            raise RequirementVersionError("ændringen skal have en titel")
        now = _now()
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            if external_ref is not None:
                existing = session.scalars(
                    select(ChangeRequestModel).where(
                        ChangeRequestModel.organization_id == organization_id,
                        ChangeRequestModel.source == source,
                        ChangeRequestModel.external_ref == external_ref,
                    )
                ).first()
                if existing is not None:
                    return _row(existing)
            numbers = session.scalars(
                select(ChangeRequestModel.request_id).where(
                    ChangeRequestModel.organization_id == organization_id
                )
            ).all()
            number = 1 + max((int(n.split("-")[1]) for n in numbers), default=0)
            row = ChangeRequestModel(
                organization_id=organization_id,
                request_id=f"CR-{number}",
                project_id=project_id,
                title=title,
                description=str(description or "").strip(),
                source=source,
                external_ref=external_ref,
                status=RECEIVED,
                requested_by=actor,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return _row(row)

    def _open(self, session, organization_id: str, request_id: str) -> ChangeRequestModel:
        row = session.get(ChangeRequestModel, (organization_id, request_id))
        if row is None:
            raise RequirementVersionError(f"ændringen {request_id} findes ikke")
        if row.status != RECEIVED:
            raise RequirementVersionError(f"ændringen {request_id} er {row.status}, ikke modtaget")
        return row

    def take_in(self, organization_id: str, request_id: str, *, board: str) -> dict[str, Any]:
        """The board takes the request into the project's open draft (made from the baseline).

        Returns the request with ``requirement_version`` set. The draft is
        then changed under Fabrik → Krav; a submitted version takes no more.
        """
        from domain.requirements_provenance import requirements_fingerprint
        from domain.requirements_readiness import assess

        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = self._open(session, organization_id, request_id)
            versions = session.scalars(
                select(RequirementVersionModel).where(
                    RequirementVersionModel.organization_id == organization_id,
                    RequirementVersionModel.project_id == row.project_id,
                )
            ).all()
            open_version = next((v for v in versions if v.status in OPEN), None)
            if open_version is not None and open_version.status != DRAFT:
                raise RequirementVersionError(
                    f"version {open_version.version} venter på styregruppen; afgør den først"
                )
            if open_version is None:
                baseline = next((v for v in versions if v.status == "approved"), None)
                if baseline is None:
                    raise RequirementVersionError(
                        "projektet har ingen baseline at ændre; godkend en kravversion først"
                    )
                now = _now()
                open_version = RequirementVersionModel(
                    organization_id=organization_id,
                    project_id=row.project_id,
                    version=1 + max(v.version for v in versions),
                    status=DRAFT,
                    based_on=baseline.version,
                    source="change_request",
                    change_request=request_id,
                    spec=dict(baseline.spec),
                    fingerprint=requirements_fingerprint(baseline.spec),
                    readiness=assess(baseline.spec),
                    created_by=board,
                    created_at=now,
                    updated_at=now,
                )
                session.add(open_version)
                session.flush()
            row.status = IN_VERSION
            row.requirement_version = open_version.version
            row.decided_by = board
            row.decision_note = f"Taget ind i kravversion {open_version.version}"
            row.updated_at = _now()
            session.flush()
            return _row(row)

    def reject(self, organization_id: str, request_id: str, *, board: str, note: str) -> dict[str, Any]:
        if not str(note or "").strip():
            raise RequirementVersionError("en afvisning skal begrundes")
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = self._open(session, organization_id, request_id)
            row.status = REJECTED
            row.decided_by = board
            row.decision_note = note.strip()
            row.updated_at = _now()
            session.flush()
            return _row(row)

    def unreported(self, organization_id: str, source: str = "redmine") -> list[dict[str, Any]]:
        """Requests whose status the source has not been told yet."""
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(ChangeRequestModel).where(
                    ChangeRequestModel.organization_id == organization_id,
                    ChangeRequestModel.source == source,
                )
            ).all()
            return [_row(r) for r in rows if r.reported != r.status]

    def mark_reported(self, organization_id: str, request_id: str, status: str) -> None:
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(ChangeRequestModel, (organization_id, request_id))
            if row is not None:
                row.reported = status
