"""Tenant-scoped storage for factory runs (milestones, events, agent logs)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .database import apply_tenant_context
from .factory_run_models import (
    FactoryAgentLogModel,
    FactoryCommandModel,
    FactoryEventModel,
    FactoryExecutionReceiptModel,
    FactoryIncidentDiagnosisModel,
    FactoryIncidentModel,
    FactoryIncidentTransitionModel,
    FactoryMilestoneModel,
    FactoryRepairAssignmentModel,
)

#: Kept per event; longer text (test output, tracebacks) is cut with a marker.
MAX_EVENT_BYTES = 64 * 1024
MAX_AGENT_LOG_BYTES = 32 * 1024 * 1024
LEVELS = ("debug", "info", "warning", "error")
#: What the board can ask the worker to do (see execution/factory_follow.py).
COMMAND_KINDS = (
    "start",
    "run_sprint",
    "review_sprint",
    "finish",
    "approve",
    "merge",
    # Decision 49: the board takes an approved change's work plan into the milestone.
    "take_change",
)
SPRINT_DECISIONS = ("approved", "corrected", "discarded")
REVIEW_MODES = ("daily", "exceptions")
OPEN_COMMAND = ("pending", "running")
#: An incident's lifecycle. ``open`` is set when the incident is registered
#: from a failed execution receipt; the board may acknowledge and resolve it,
#: or reopen a resolved one. Transitions are append-only and versioned.
INCIDENT_STATUSES = ("open", "acknowledged", "resolved")
INCIDENT_TRANSITIONS = {
    ("open", "acknowledged"),
    ("acknowledged", "resolved"),
    ("open", "resolved"),
    ("resolved", "open"),
}
#: A repair assignment's one-step lifecycle. ``verified`` demands a
#: recorded, passed execution receipt and an independent verifier.
REPAIR_STATUSES = ("open", "verified", "rejected", "escalated")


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
    # Immutable execution receipts
    # ---------------------------------------------------------------- #
    def append_execution_receipt(
        self,
        organization_id: str,
        recorded_by: str,
        manifest: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist a runner manifest once; retries are idempotent, mutations conflict."""
        document = json.loads(json.dumps(dict(manifest), sort_keys=True))
        required = (
            "receipt_id",
            "execution_id",
            "milestone_id",
            "requested_actor_id",
            "stage",
            "candidate",
            "runner",
            "command",
            "started_at",
            "finished_at",
            "timeout_seconds",
            "status",
            "output_sha256",
            "output_bytes",
        )
        if any(key not in document for key in required):
            raise FactoryRunError("execution receipt is missing required fields")
        if document.get("schema_version") != 1:
            raise FactoryRunError("unsupported execution receipt schema version")
        for key in ("receipt_id", "execution_id", "milestone_id"):
            value = document.get(key)
            if not isinstance(value, str) or not value or len(value) > 128:
                raise FactoryRunError(f"invalid execution receipt {key}")
        candidate = document.get("candidate")
        if not isinstance(candidate, dict) or any(
            not isinstance(candidate.get(key), str)
            or len(candidate[key]) != 40
            or any(ch not in "0123456789abcdef" for ch in candidate[key])
            for key in ("commit_sha", "tree_sha", "commit_sha_after", "tree_sha_after")
        ):
            raise FactoryRunError("execution receipt candidate must contain Git commit and tree SHAs")
        for key in ("working_tree_sha256_before", "working_tree_sha256_after"):
            value = candidate.get(key)
            if not isinstance(value, str) or len(value) != 64 or any(
                ch not in "0123456789abcdef" for ch in value
            ):
                raise FactoryRunError("execution receipt must bind working-tree digests")
        expected_unchanged = (
            candidate["commit_sha"] == candidate["commit_sha_after"]
            and candidate["tree_sha"] == candidate["tree_sha_after"]
            and candidate["working_tree_sha256_before"]
            == candidate["working_tree_sha256_after"]
        )
        if (
            type(candidate.get("unchanged")) is not bool
            or candidate["unchanged"] != expected_unchanged
        ):
            raise FactoryRunError("execution receipt working-tree state is inconsistent")
        runner = document.get("runner")
        if not isinstance(runner, dict) or not isinstance(runner.get("sandbox"), str):
            raise FactoryRunError("execution receipt must identify its sandbox")
        command = document.get("command")
        if (
            not isinstance(command, list)
            or not command
            or len(command) > 64
            or any(not isinstance(part, str) or len(part) > 4096 for part in command)
        ):
            raise FactoryRunError("invalid execution receipt command")
        timeout_seconds = document.get("timeout_seconds")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86400:
            raise FactoryRunError("invalid execution timeout")
        if document.get("status") not in {"passed", "failed"}:
            raise FactoryRunError("execution receipt status must be passed or failed")
        if document["status"] == "passed" and (
            type(document.get("exit_code")) is not int
            or document.get("exit_code") != 0
            or not expected_unchanged
        ):
            raise FactoryRunError(
                "a passed execution receipt requires exit code 0 and an unchanged candidate"
            )
        digest = document.get("output_sha256")
        if not isinstance(digest, str) or len(digest) != 64 or any(
            ch not in "0123456789abcdef" for ch in digest
        ):
            raise FactoryRunError("invalid execution output digest")
        output_bytes = document.get("output_bytes")
        if type(output_bytes) is not int or output_bytes < 0:
            raise FactoryRunError("invalid execution output byte count")
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        if len(encoded) > MAX_EVENT_BYTES:
            raise FactoryRunError("execution receipt manifest is too large")
        try:
            started_at = datetime.fromisoformat(str(document["started_at"]))
            finished_at = datetime.fromisoformat(str(document["finished_at"]))
        except ValueError as exc:
            raise FactoryRunError("execution receipt timestamps must be ISO 8601") from exc
        if (
            started_at.tzinfo is None
            or finished_at.tzinfo is None
            or finished_at < started_at
        ):
            raise FactoryRunError("execution receipt timestamps are invalid")
        manifest_sha256 = hashlib.sha256(encoded).hexdigest()
        now = _now()
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            if session.get(
                FactoryMilestoneModel,
                (organization_id, document["milestone_id"]),
            ) is None:
                raise FactoryRunNotFound(
                    f"no milestone {document['milestone_id']} for execution receipt"
                )
            existing = session.scalar(
                select(FactoryExecutionReceiptModel).where(
                    FactoryExecutionReceiptModel.organization_id == organization_id,
                    FactoryExecutionReceiptModel.execution_id == document["execution_id"],
                )
            )
            if existing is not None:
                if existing.manifest_sha256 != manifest_sha256:
                    raise FactoryRunConflict("execution id already has a different receipt")
                self._register_incident(
                    session, organization_id, recorded_by, document, manifest_sha256
                )
                return self._execution_receipt(existing)
            row = FactoryExecutionReceiptModel(
                organization_id=organization_id,
                receipt_id=document["receipt_id"],
                execution_id=document["execution_id"],
                milestone_id=document["milestone_id"],
                recorded_by=recorded_by[:128],
                recorded_at=now,
                manifest_sha256=manifest_sha256,
                manifest=document,
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict("execution receipt already exists") from exc
            self._register_incident(
                session, organization_id, recorded_by, document, manifest_sha256
            )
            return self._execution_receipt(row)

    @staticmethod
    def _execution_receipt(row: FactoryExecutionReceiptModel) -> dict[str, Any]:
        return {
            "receipt_id": row.receipt_id,
            "execution_id": row.execution_id,
            "milestone_id": row.milestone_id,
            "recorded_by": row.recorded_by,
            "recorded_at": _iso(row.recorded_at),
            "manifest_sha256": row.manifest_sha256,
            "manifest": dict(row.manifest),
        }

    def list_execution_receipts(
        self, organization_id: str, milestone_id: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(FactoryExecutionReceiptModel)
                .where(
                    FactoryExecutionReceiptModel.organization_id == organization_id,
                    FactoryExecutionReceiptModel.milestone_id == milestone_id,
                )
                .order_by(FactoryExecutionReceiptModel.recorded_at)
                .limit(limit)
            ).all()
            return [self._execution_receipt(row) for row in rows]

    # ---------------------------------------------------------------- #
    # Incidents (GAP-343 slice: #353)
    # ---------------------------------------------------------------- #
    @staticmethod
    def _incident_summary(document: Mapping[str, Any]) -> str:
        """A bounded, human-readable summary with no raw output."""
        stage = str(document.get("stage") or "execution")
        candidate = document.get("candidate") or {}
        commit = str(candidate.get("commit_sha") or "")[:12]
        exit_code = document.get("exit_code")
        parts = [stage, "failed"]
        if commit:
            parts.append(f"on {commit}")
        if type(exit_code) is int:
            parts.append(f"exit {exit_code}")
        return " ".join(parts)[:512]

    @classmethod
    def _register_incident(
        cls,
        session: Any,
        organization_id: str,
        registered_by: str,
        document: Mapping[str, Any],
        manifest_sha256: str,
    ) -> dict[str, Any] | None:
        """Register one incident for a failed receipt, idempotently.

        Runs inside the receipt's transaction: if the incident cannot be
        persisted, the receipt is not accepted either (fail-closed). The
        identity is copied from the validated receipt document once and
        never changes; retries return the existing incident.
        """
        if document.get("status") != "failed":
            return None
        candidate = dict(document.get("candidate") or {})
        existing = session.scalar(
            select(FactoryIncidentModel).where(
                FactoryIncidentModel.organization_id == organization_id,
                FactoryIncidentModel.execution_id == document["execution_id"],
            )
        )
        if existing is not None:
            if (
                existing.receipt_id != document["receipt_id"]
                or existing.receipt_manifest_sha256 != manifest_sha256
            ):
                raise FactoryRunConflict(
                    "execution id already has a different incident"
                )
            return cls._incident(existing, [])
        now = _now()
        incident_id = uuid.uuid4().hex
        row = FactoryIncidentModel(
            organization_id=organization_id,
            incident_id=incident_id,
            execution_id=document["execution_id"],
            receipt_id=document["receipt_id"],
            milestone_id=document["milestone_id"],
            receipt_manifest_sha256=manifest_sha256,
            candidate_commit_sha=candidate["commit_sha"],
            candidate_tree_sha=candidate["tree_sha"],
            stage=str(document.get("stage") or "unknown")[:64],
            summary=cls._incident_summary(document),
            status="open",
            lifecycle_version=1,
            registered_by=registered_by[:128],
            registered_at=now,
            updated_at=now,
        )
        session.add(row)
        session.add(
            FactoryIncidentTransitionModel(
                organization_id=organization_id,
                incident_id=incident_id,
                seq=1,
                from_status=None,
                to_status="open",
                actor=registered_by[:128],
                note=(
                    f"registered from failed execution receipt "
                    f"{document['receipt_id']}"
                )[:2000],
                recorded_at=now,
            )
        )
        try:
            session.flush()
        except IntegrityError as exc:
            raise FactoryRunConflict("incident already exists") from exc
        return cls._incident(row, [])

    @staticmethod
    def _incident(
        row: FactoryIncidentModel, transitions: Sequence[FactoryIncidentTransitionModel]
    ) -> dict[str, Any]:
        return {
            "incident_id": row.incident_id,
            "execution_id": row.execution_id,
            "receipt_id": row.receipt_id,
            "milestone_id": row.milestone_id,
            "receipt_manifest_sha256": row.receipt_manifest_sha256,
            "candidate_commit_sha": row.candidate_commit_sha,
            "candidate_tree_sha": row.candidate_tree_sha,
            "stage": row.stage,
            "summary": row.summary,
            "status": row.status,
            "lifecycle_version": row.lifecycle_version,
            "registered_by": row.registered_by,
            "registered_at": _iso(row.registered_at),
            "updated_at": _iso(row.updated_at),
            "transitions": [
                {
                    "seq": transition.seq,
                    "from_status": transition.from_status,
                    "to_status": transition.to_status,
                    "actor": transition.actor,
                    "note": transition.note,
                    "recorded_at": _iso(transition.recorded_at),
                }
                for transition in transitions
            ],
        }

    def list_incidents(
        self,
        organization_id: str,
        *,
        milestone_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            query = select(FactoryIncidentModel).where(
                FactoryIncidentModel.organization_id == organization_id
            )
            if milestone_id:
                query = query.where(FactoryIncidentModel.milestone_id == milestone_id)
            if status:
                query = query.where(FactoryIncidentModel.status == status)
            rows = session.scalars(
                query.order_by(FactoryIncidentModel.registered_at).limit(limit)
            ).all()
            return [self._incident(row, []) for row in rows]

    def get_incident(
        self, organization_id: str, incident_id: str
    ) -> dict[str, Any]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(FactoryIncidentModel, (organization_id, incident_id))
            if row is None:
                raise FactoryRunNotFound(f"no incident {incident_id}")
            transitions = session.scalars(
                select(FactoryIncidentTransitionModel)
                .where(
                    FactoryIncidentTransitionModel.organization_id == organization_id,
                    FactoryIncidentTransitionModel.incident_id == incident_id,
                )
                .order_by(FactoryIncidentTransitionModel.seq)
            ).all()
            return self._incident(row, transitions)

    def record_incident_transition(
        self,
        organization_id: str,
        incident_id: str,
        to_status: str,
        actor: str,
        *,
        note: str = "",
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Move an incident's lifecycle forward; append-only and versioned.

        The transition is validated against the current status read in the
        same transaction and the version bump is conditional, so two
        concurrent transitions cannot both succeed.
        """
        if to_status not in INCIDENT_STATUSES:
            raise FactoryRunError(f"invalid incident status {to_status!r}")
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryIncidentModel,
                (organization_id, incident_id),
                with_for_update=True,
            )
            if row is None:
                raise FactoryRunNotFound(f"no incident {incident_id}")
            if expected_version is not None and row.lifecycle_version != int(
                expected_version
            ):
                raise FactoryRunConflict("incident changed concurrently")
            if (row.status, to_status) not in INCIDENT_TRANSITIONS:
                raise FactoryRunError(
                    f"incident cannot move from {row.status!r} to {to_status!r}"
                )
            current_version = row.lifecycle_version
            from_status = row.status
            row.status = to_status
            row.lifecycle_version = current_version + 1
            row.updated_at = _now()
            session.add(
                FactoryIncidentTransitionModel(
                    organization_id=organization_id,
                    incident_id=incident_id,
                    seq=current_version + 1,
                    from_status=from_status,
                    to_status=to_status,
                    actor=actor[:128],
                    note=str(note)[:2000],
                    recorded_at=_now(),
                )
            )
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict("incident transition already exists") from exc
            return self._incident(row, [])

    # ---------------------------------------------------------------- #
    # Self-repair chain (GAP-SD-02/03, issue #343)
    # ---------------------------------------------------------------- #
    @staticmethod
    def _diagnosis(row: FactoryIncidentDiagnosisModel) -> dict[str, Any]:
        return {
            "diagnosis_id": row.diagnosis_id,
            "incident_id": row.incident_id,
            "execution_id": row.execution_id,
            "receipt_id": row.receipt_id,
            "milestone_id": row.milestone_id,
            "stage": row.stage,
            "origin": row.origin,
            "evidence": row.evidence,
            "action": row.action,
            "requires_human": row.requires_human,
            "acceptance_tests": json.loads(row.acceptance_tests or "[]"),
            "diagnosis_sha256": row.diagnosis_sha256,
            "diagnosed_by": row.diagnosed_by,
            "diagnosed_at": _iso(row.diagnosed_at),
        }

    @staticmethod
    def _repair_assignment(row: FactoryRepairAssignmentModel) -> dict[str, Any]:
        return {
            "assignment_id": row.assignment_id,
            "incident_id": row.incident_id,
            "diagnosis_id": row.diagnosis_id,
            "diagnosis_sha256": row.diagnosis_sha256,
            "milestone_id": row.milestone_id,
            "stage": row.stage,
            "failed_commit_sha": row.failed_commit_sha,
            "failed_tree_sha": row.failed_tree_sha,
            "repair_candidate_commit_sha": row.repair_candidate_commit_sha,
            "repair_candidate_tree_sha": row.repair_candidate_tree_sha,
            "acceptance_tests": json.loads(row.acceptance_tests or "[]"),
            "status": row.status,
            "lifecycle_version": row.lifecycle_version,
            "repair_producer": row.repair_producer,
            "verifier_producer": row.verifier_producer,
            "created_by": row.created_by,
            "verified_by": row.verified_by,
            "verified_at": _iso(row.verified_at) if row.verified_at else None,
            "evidence_receipt_id": row.evidence_receipt_id,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    def record_diagnosis(
        self,
        organization_id: str,
        incident_id: str,
        diagnosed_by: str,
        *,
        exit_code: int | None = None,
        detail: str = "",
        failed_tests: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Diagnose an incident from documented signals; idempotent.

        The same signals yield the same sealed diagnosis; different
        signals yield a new, auditable diagnosis. Fail-closed: the
        incident must exist in the same tenant.
        """
        from execution.self_repair import diagnose_incident

        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            incident_row = session.get(
                FactoryIncidentModel, (organization_id, incident_id)
            )
            if incident_row is None:
                raise FactoryRunNotFound(f"no incident {incident_id}")
            diagnosis = diagnose_incident(
                self._incident(incident_row, []),
                exit_code=exit_code,
                detail=detail,
                failed_tests=failed_tests,
            )
            existing = session.scalar(
                select(FactoryIncidentDiagnosisModel).where(
                    FactoryIncidentDiagnosisModel.organization_id
                    == organization_id,
                    FactoryIncidentDiagnosisModel.incident_id == incident_id,
                    FactoryIncidentDiagnosisModel.diagnosis_sha256
                    == diagnosis.diagnosis_sha256,
                )
            )
            if existing is not None:
                return self._diagnosis(existing)
            row = FactoryIncidentDiagnosisModel(
                organization_id=organization_id,
                diagnosis_id=diagnosis.diagnosis_sha256[:32],
                incident_id=incident_id,
                execution_id=diagnosis.execution_id,
                receipt_id=diagnosis.receipt_id,
                milestone_id=diagnosis.milestone_id,
                stage=diagnosis.stage,
                origin=diagnosis.origin.name.lower(),
                evidence=diagnosis.evidence[:2000],
                action=diagnosis.action.value,
                requires_human=diagnosis.requires_human,
                acceptance_tests=json.dumps(list(diagnosis.acceptance_tests)),
                diagnosis_sha256=diagnosis.diagnosis_sha256,
                diagnosed_by=diagnosed_by[:128],
                diagnosed_at=_now(),
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict("diagnosis already exists") from exc
            return self._diagnosis(row)

    def get_diagnosis(
        self, organization_id: str, diagnosis_id: str
    ) -> dict[str, Any]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryIncidentDiagnosisModel, (organization_id, diagnosis_id)
            )
            if row is None:
                raise FactoryRunNotFound(f"no diagnosis {diagnosis_id}")
            return self._diagnosis(row)

    def list_diagnoses(
        self, organization_id: str, incident_id: str
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(FactoryIncidentDiagnosisModel)
                .where(
                    FactoryIncidentDiagnosisModel.organization_id
                    == organization_id,
                    FactoryIncidentDiagnosisModel.incident_id == incident_id,
                )
                .order_by(FactoryIncidentDiagnosisModel.diagnosed_at)
            ).all()
            return [self._diagnosis(row) for row in rows]

    def create_repair_assignment(
        self,
        organization_id: str,
        diagnosis_id: str,
        created_by: str,
        *,
        repair_producer: str,
        verifier_producer: str,
    ) -> dict[str, Any]:
        """Create the controlled repair delivery for one diagnosis.

        The assignment is content-derived (deterministic id), so retries
        are idempotent. Only an automatic action (a classified code
        failure) is allowed; the verifier producer must differ from the
        repairer's - fail-closed in this transaction, not in the agent.
        """
        from execution.self_repair import SelfRepairError, build_repair_assignment

        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            diagnosis_row = session.get(
                FactoryIncidentDiagnosisModel,
                (organization_id, diagnosis_id),
            )
            if diagnosis_row is None:
                raise FactoryRunNotFound(f"no diagnosis {diagnosis_id}")
            diagnosis = self._diagnosis(diagnosis_row)
            incident_row = session.get(
                FactoryIncidentModel, (organization_id, diagnosis["incident_id"])
            )
            if incident_row is None:
                raise FactoryRunNotFound(
                    f"no incident {diagnosis['incident_id']}"
                )
            from dataclasses import replace as dataclass_replace
            from execution.self_repair import Diagnosis as DiagnosisModel
            from execution.self_repair import RepairAction
            from services.error_classification import FailureOrigin

            sealed = dataclass_replace(
                DiagnosisModel(
                    incident_id=diagnosis["incident_id"],
                    execution_id=diagnosis["execution_id"],
                    receipt_id=diagnosis["receipt_id"],
                    milestone_id=diagnosis["milestone_id"],
                    stage=diagnosis["stage"],
                    origin=FailureOrigin[str(diagnosis["origin"]).upper()],
                    evidence=diagnosis["evidence"],
                    action=RepairAction(str(diagnosis["action"])),
                    requires_human=bool(diagnosis["requires_human"]),
                    acceptance_tests=tuple(diagnosis["acceptance_tests"]),
                ),
                diagnosis_sha256=diagnosis["diagnosis_sha256"],
            )
            try:
                assignment = build_repair_assignment(
                    sealed,
                    organization_id=organization_id,
                    failed_commit_sha=incident_row.candidate_commit_sha,
                    failed_tree_sha=incident_row.candidate_tree_sha,
                    repair_producer=repair_producer,
                    verifier_producer=verifier_producer,
                    created_by=created_by,
                )
            except SelfRepairError as exc:
                raise FactoryRunError(str(exc)) from exc
            existing = session.get(
                FactoryRepairAssignmentModel,
                (organization_id, assignment.assignment_id),
            )
            if existing is not None:
                return self._repair_assignment(existing)
            row = FactoryRepairAssignmentModel(
                organization_id=organization_id,
                assignment_id=assignment.assignment_id,
                incident_id=assignment.incident_id,
                diagnosis_id=diagnosis_id,
                diagnosis_sha256=assignment.diagnosis_sha256,
                milestone_id=assignment.milestone_id,
                stage=assignment.stage,
                failed_commit_sha=incident_row.candidate_commit_sha,
                failed_tree_sha=incident_row.candidate_tree_sha,
                acceptance_tests=json.dumps(list(assignment.acceptance_tests)),
                status="open",
                lifecycle_version=1,
                repair_producer=assignment.repair_producer,
                verifier_producer=assignment.verifier_producer,
                created_by=created_by[:128],
                created_at=_now(),
                updated_at=_now(),
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict(
                    "repair assignment already exists"
                ) from exc
            return self._repair_assignment(row)

    def record_repair_candidate(
        self,
        organization_id: str,
        assignment_id: str,
        recorded_by: str,
        *,
        repair_candidate_commit_sha: str,
        repair_candidate_tree_sha: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Record the delivered repair's own candidate, once, fail-closed.

        Only the trusted worker chain records the delivered repair's
        commit and tree (the API writer dependency enforces this); the
        repair agent can never attest its own candidate. The recording
        is immutable: a retry with the identical candidate is idempotent,
        a different candidate is a conflict. Verifications race on the
        lifecycle version, so recording bumps it and a verification that
        read a candidate-less assignment loses.
        """
        for name, value in (
            ("repair_candidate_commit_sha", repair_candidate_commit_sha),
            ("repair_candidate_tree_sha", repair_candidate_tree_sha),
        ):
            if (
                not isinstance(value, str)
                or len(value) != 40
                or any(ch not in "0123456789abcdef" for ch in value)
            ):
                raise FactoryRunError(f"{name} must be a Git SHA")
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryRepairAssignmentModel,
                (organization_id, assignment_id),
                with_for_update=True,
            )
            if row is None:
                raise FactoryRunNotFound(f"no repair assignment {assignment_id}")
            if expected_version is not None and row.lifecycle_version != int(
                expected_version
            ):
                raise FactoryRunConflict("repair assignment changed concurrently")
            if row.status != "open":
                raise FactoryRunError(
                    f"repair assignment is already {row.status!r}"
                )
            recorded = (
                row.repair_candidate_commit_sha,
                row.repair_candidate_tree_sha,
            )
            if all(recorded):
                if recorded != (
                    repair_candidate_commit_sha,
                    repair_candidate_tree_sha,
                ):
                    raise FactoryRunConflict(
                        "repair candidate is already recorded with another candidate"
                    )
                return self._repair_assignment(row)
            if any(recorded):
                raise FactoryRunConflict(
                    "repair candidate recording is incomplete; refusing to guess"
                )
            row.repair_candidate_commit_sha = repair_candidate_commit_sha
            row.repair_candidate_tree_sha = repair_candidate_tree_sha
            row.lifecycle_version += 1
            row.updated_at = _now()
            return self._repair_assignment(row)

    def get_repair_assignment(
        self, organization_id: str, assignment_id: str
    ) -> dict[str, Any]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryRepairAssignmentModel, (organization_id, assignment_id)
            )
            if row is None:
                raise FactoryRunNotFound(f"no repair assignment {assignment_id}")
            return self._repair_assignment(row)

    def list_repair_assignments(
        self,
        organization_id: str,
        *,
        milestone_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            query = select(FactoryRepairAssignmentModel).where(
                FactoryRepairAssignmentModel.organization_id == organization_id
            )
            if milestone_id:
                query = query.where(
                    FactoryRepairAssignmentModel.milestone_id == milestone_id
                )
            if status:
                query = query.where(FactoryRepairAssignmentModel.status == status)
            rows = session.scalars(
                query.order_by(FactoryRepairAssignmentModel.created_at).limit(limit)
            ).all()
            return [self._repair_assignment(row) for row in rows]

    def verify_repair_assignment(
        self,
        organization_id: str,
        assignment_id: str,
        verified_by: str,
        *,
        verifier_producer: str,
        evidence_receipt_id: str,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Record an independent, evidence-backed verification.

        Fail-closed: the evidence is a recorded, passed execution receipt
        in the same tenant for the same milestone and stage; the verifier
        is the appointed independent producer and not the repairer; a
        concurrent verification loses the version race, never the audit.
        The verified repair closes its incident in the same transaction
        (open or acknowledged -> resolved, audited in the transition
        log); an already-resolved incident refuses the verification.
        """
        from execution.self_repair import SelfRepairError, verify_repair_assignment

        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryRepairAssignmentModel,
                (organization_id, assignment_id),
                with_for_update=True,
            )
            if row is None:
                raise FactoryRunNotFound(f"no repair assignment {assignment_id}")
            if expected_version is not None and row.lifecycle_version != int(
                expected_version
            ):
                raise FactoryRunConflict("repair assignment changed concurrently")
            if row.status != "open":
                raise FactoryRunError(
                    f"repair assignment is already {row.status!r}"
                )
            # Lifecycle conflicts take precedence over evidence validation:
            # a closed incident cannot be reopened by presenting any receipt.
            incident = session.get(
                FactoryIncidentModel,
                (organization_id, row.incident_id),
                with_for_update=True,
            )
            if incident is None:
                raise FactoryRunNotFound(f"no incident {row.incident_id}")
            if (incident.status, "resolved") not in INCIDENT_TRANSITIONS:
                raise FactoryRunConflict(
                    f"incident is already {incident.status!r}"
                )
            receipt_row = session.get(
                FactoryExecutionReceiptModel,
                (organization_id, evidence_receipt_id),
            )
            if receipt_row is None:
                raise FactoryRunNotFound(
                    f"no execution receipt {evidence_receipt_id}"
                )
            receipt = dict(receipt_row.manifest)
            from dataclasses import replace as dataclass_replace
            from execution.self_repair import RepairAssignment as AssignmentModel

            try:
                verify_repair_assignment(
                    dataclass_replace(
                        AssignmentModel(
                            assignment_id=row.assignment_id,
                            organization_id=organization_id,
                            incident_id=row.incident_id,
                            diagnosis_sha256=row.diagnosis_sha256,
                            milestone_id=row.milestone_id,
                            stage=row.stage,
                            failed_commit_sha=row.failed_commit_sha,
                            failed_tree_sha=row.failed_tree_sha or "",
                            acceptance_tests=tuple(
                                json.loads(row.acceptance_tests or "[]")
                            ),
                            repair_producer=row.repair_producer,
                            verifier_producer=row.verifier_producer,
                            created_by=row.created_by,
                            repair_candidate_commit_sha=row.repair_candidate_commit_sha or "",
                            repair_candidate_tree_sha=row.repair_candidate_tree_sha or "",
                        )
                    ),
                    verifier_actor=verified_by,
                    verifier_producer=verifier_producer,
                    evidence_receipt=receipt,
                )
            except SelfRepairError as exc:
                raise FactoryRunError(str(exc)) from exc
            row.status = "verified"
            row.lifecycle_version += 1
            row.verified_by = verified_by[:128]
            row.verified_at = _now()
            row.evidence_receipt_id = evidence_receipt_id
            row.updated_at = _now()
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict(
                    "repair verification already exists"
                ) from exc
            # Closed loop (GAP-SD-03): a verified repair resolves its
            # incident in the same transaction - the board's verification
            # decision is the only thing that closes it, and the move is
            # audited in the incident's append-only transition log.
            from_status = incident.status
            incident.status = "resolved"
            incident.lifecycle_version += 1
            incident.updated_at = _now()
            session.add(
                FactoryIncidentTransitionModel(
                    organization_id=organization_id,
                    incident_id=row.incident_id,
                    seq=incident.lifecycle_version,
                    from_status=from_status,
                    to_status="resolved",
                    actor=verified_by[:128],
                    note=(
                        f"resolved by verified repair {row.assignment_id} "
                        f"(evidence {evidence_receipt_id}, verifier {verified_by} "
                        f"on {verifier_producer})"
                    )[:2000],
                    recorded_at=_now(),
                )
            )
            try:
                session.flush()
            except IntegrityError as exc:
                raise FactoryRunConflict(
                    "incident transition already exists"
                ) from exc
            result = self._repair_assignment(row)
            result["incident"] = self._incident(incident, [])
            return result

    # ---------------------------------------------------------------- #
    # Agent logs
    # ---------------------------------------------------------------- #
    def put_agent_log(
        self,
        organization_id: str,
        digest: str,
        content: str,
        workflow_id: str | None = None,
    ) -> str:
        """Store one content-addressed agent log entry, optionally edge-linked.

        The ``workflow_id`` edge is accepted as reported by the authenticated
        caller at write time and is never derived from the log content.
        Content-addressed replay stays idempotent; a replay naming a
        *different* workflow than the persisted edge is a conflict
        (fail-closed), while an edgeless replay is tolerated.
        """
        data = content.encode("utf-8")
        if len(data) > MAX_AGENT_LOG_BYTES:
            raise FactoryRunError("agent log entry is too large")
        if hashlib.sha256(data).hexdigest() != digest:
            raise FactoryRunError("agent log content does not match its digest")
        try:
            with self._sessions() as session, session.begin():
                apply_tenant_context(session, organization_id)
                existing = session.get(FactoryAgentLogModel, (organization_id, digest))
                if existing is not None:
                    if (
                        existing.workflow_id is not None
                        and workflow_id is not None
                        and existing.workflow_id != workflow_id
                    ):
                        raise FactoryRunConflict(
                            f"agent log sha256:{digest} is already linked to "
                            f"workflow {existing.workflow_id}"
                        )
                    return f"sha256:{digest}"
                session.add(
                    FactoryAgentLogModel(
                        organization_id=organization_id,
                        digest=digest,
                        content=content,
                        size=len(data),
                        workflow_id=workflow_id,
                        created_at=_now(),
                    )
                )
        except IntegrityError:
            pass  # the same content written concurrently: content-addressed
        return f"sha256:{digest}"

    def agent_log_workflow(self, organization_id: str, digest: str) -> str | None:
        """The persisted workflow edge of one agent log entry, if any."""
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(FactoryAgentLogModel, (organization_id, digest))
            if row is None:
                raise FactoryRunNotFound(f"agent log sha256:{digest} not found")
            return row.workflow_id

    def workflow_agent_logs(
        self, organization_id: str, workflow_id: str, *, limit: int = 50
    ) -> list[FactoryAgentLogModel]:
        """Only rows carrying the persisted edge — never guessed joins."""
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = (
                session.query(FactoryAgentLogModel)
                .filter(
                    FactoryAgentLogModel.organization_id == organization_id,
                    FactoryAgentLogModel.workflow_id == workflow_id,
                )
                .order_by(FactoryAgentLogModel.created_at.desc())
                .limit(limit)
                .all()
            )
            session.expunge_all()
            return list(rows)

    def get_agent_log(self, organization_id: str, digest: str) -> str:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            row = session.get(FactoryAgentLogModel, (organization_id, digest))
            if row is None:
                raise FactoryRunNotFound(f"agent log sha256:{digest} not found")
            if hashlib.sha256(row.content.encode("utf-8")).hexdigest() != digest:
                raise FactoryRunError(f"agent log sha256:{digest} does not match")
            return row.content

    # ---------------------------------------------------------------- #
    # Commands: the board asks, the worker carries out
    # ---------------------------------------------------------------- #
    @staticmethod
    def _command(row: FactoryCommandModel) -> dict[str, Any]:
        return {
            "command_id": row.command_id,
            "milestone_id": row.milestone_id,
            "kind": row.kind,
            "payload": dict(row.payload or {}),
            "requested_by": row.requested_by,
            "requested_at": _iso(row.requested_at),
            "status": row.status,
            "claimed_by": row.claimed_by,
            "claimed_at": _iso(row.claimed_at) if row.claimed_at else None,
            "finished_at": _iso(row.finished_at) if row.finished_at else None,
            "outcome": row.outcome,
        }

    def request_command(
        self,
        organization_id: str,
        milestone_id: str,
        kind: str,
        payload: Mapping[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        """Queue a command. Refused while another command for the milestone is open:
        the board decides one thing at a time, and a double click is not two."""
        payload = self._checked_command(kind, payload)
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            exists = (
                session.get(FactoryMilestoneModel, (organization_id, milestone_id))
                is not None
            )
            if kind == "start" and exists:
                raise FactoryRunConflict(f"milestone {milestone_id} is already started")
            if kind != "start" and not exists:
                raise FactoryRunNotFound(f"no milestone {milestone_id}")
            open_row = session.scalars(
                select(FactoryCommandModel).where(
                    FactoryCommandModel.organization_id == organization_id,
                    FactoryCommandModel.milestone_id == milestone_id,
                    FactoryCommandModel.status.in_(OPEN_COMMAND),
                )
            ).first()
            if open_row is not None:
                raise FactoryRunConflict(
                    f"{open_row.kind} requested by {open_row.requested_by} is still "
                    f"{open_row.status}"
                )
            row = FactoryCommandModel(
                organization_id=organization_id,
                command_id=uuid.uuid4().hex,
                milestone_id=milestone_id,
                kind=kind,
                payload=payload,
                requested_by=requested_by[:128],
                requested_at=_now(),
                status="pending",
            )
            session.add(row)
            session.flush()
            return self._command(row)

    @staticmethod
    def _checked_command(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if kind not in COMMAND_KINDS:
            raise FactoryRunError(f"command must be one of {COMMAND_KINDS}")
        clean: dict[str, Any] = {}
        if kind in {"start", "take_change"}:
            workflow_id = str(payload.get("workflow_id") or "").strip()
            if not workflow_id or len(workflow_id) > 128:
                raise FactoryRunError(f"a {kind} names the pipeline (workflow_id)")
            if kind == "take_change":
                clean["workflow_id"] = workflow_id
        if kind == "start":
            review_mode = payload.get("review_mode") or "daily"
            if review_mode not in REVIEW_MODES:
                raise FactoryRunError(f"review mode must be one of {REVIEW_MODES}")
            clean.update(workflow_id=workflow_id, review_mode=review_mode)
        if kind in {"run_sprint", "review_sprint"}:
            sprint = payload.get("sprint")
            if type(sprint) is not int or sprint < 1:
                raise FactoryRunError("the command names a sprint (1, 2, ...)")
            clean["sprint"] = sprint
        if kind == "review_sprint":
            if payload.get("decision") not in SPRINT_DECISIONS:
                raise FactoryRunError(f"decision must be one of {SPRINT_DECISIONS}")
            clean["decision"] = payload["decision"]
            clean["note"] = str(payload.get("note") or "")[:2000]
        return clean

    def list_commands(
        self, organization_id: str, milestone_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(FactoryCommandModel)
                .where(
                    FactoryCommandModel.organization_id == organization_id,
                    FactoryCommandModel.milestone_id == milestone_id,
                )
                .order_by(FactoryCommandModel.requested_at.desc())
                .limit(max(1, min(limit, 200)))
            ).all()
            return [self._command(r) for r in rows]

    def claim_command(
        self, organization_id: str, worker: str, milestone_id: str | None = None
    ) -> dict[str, Any] | None:
        """The oldest pending command, now running and owned by ``worker``."""
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            query = (
                select(FactoryCommandModel)
                .where(
                    FactoryCommandModel.organization_id == organization_id,
                    FactoryCommandModel.status == "pending",
                )
                .order_by(FactoryCommandModel.requested_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if milestone_id:
                query = query.where(FactoryCommandModel.milestone_id == milestone_id)
            row = session.scalars(query).first()
            if row is None:
                return None
            row.status, row.claimed_by, row.claimed_at = "running", worker[:128], _now()
            return self._command(row)

    def finish_command(
        self,
        organization_id: str,
        command_id: str,
        worker: str,
        *,
        status: str,
        outcome: str,
    ) -> dict[str, Any]:
        if status not in {"done", "failed"}:
            raise FactoryRunError("a command ends done or failed")
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            row = session.get(
                FactoryCommandModel, (organization_id, command_id), with_for_update=True
            )
            if row is None:
                raise FactoryRunNotFound(f"no command {command_id}")
            if row.status != "running" or row.claimed_by != worker[:128]:
                raise FactoryRunConflict("the command is not running for this worker")
            row.status, row.outcome, row.finished_at = status, outcome[:4000], _now()
            return self._command(row)

    def abandon_commands(self, organization_id: str, worker: str) -> list[str]:
        """On a worker's start: its commands still marked running were cut off.

        They end as failed, so the milestone is not blocked and the board sees
        that the command must be asked for again if it is still wanted.
        """
        with self._sessions() as session, session.begin():
            apply_tenant_context(session, organization_id)
            rows = session.scalars(
                select(FactoryCommandModel).where(
                    FactoryCommandModel.organization_id == organization_id,
                    FactoryCommandModel.status == "running",
                    FactoryCommandModel.claimed_by == worker[:128],
                )
            ).all()
            for row in rows:
                row.status, row.finished_at = "failed", _now()
                row.outcome = (
                    "the worker restarted while the command was running; "
                    "check the run log and ask again if it is still wanted"
                )
            return [r.command_id for r in rows]
