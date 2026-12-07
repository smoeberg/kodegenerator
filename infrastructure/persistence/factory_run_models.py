"""Durable rows for a factory run: milestone state, its event log, agent logs.

The worker that runs a milestone writes here through the API, so the board
sees in the GUI what the factory does while it does it (completion plan,
step 8 screen). All three tables are scoped to one organization.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class FactoryMilestoneModel(Base):
    """One milestone's state document, replaced with optimistic concurrency."""

    __tablename__ = "factory_milestones"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    milestone_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class FactoryEventModel(Base):
    """An append-only line in the run log: what happened, when, where."""

    __tablename__ = "factory_events"
    event_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[str] = mapped_column(String(128), nullable=False)
    milestone_id: Mapped[str] = mapped_column(String(128), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    sprint: Mapped[int | None] = mapped_column(Integer)
    package_id: Mapped[str | None] = mapped_column(String(128))
    role: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    __table_args__ = (
        Index(
            "ix_factory_events_milestone",
            "organization_id",
            "milestone_id",
            "event_id",
        ),
    )


class FactoryExecutionReceiptModel(Base):
    """Immutable, tenant-scoped manifest for one actual factory suite execution."""

    __tablename__ = "factory_execution_receipts"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(128), nullable=False)
    milestone_id: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest: Mapped[dict] = mapped_column(JSON, nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "execution_id", name="uq_factory_receipt_execution"
        ),
        ForeignKeyConstraint(
            ["organization_id", "milestone_id"],
            ["factory_milestones.organization_id", "factory_milestones.milestone_id"],
            name="fk_factory_receipt_milestone_org",
        ),
        Index(
            "ix_factory_execution_receipts_milestone",
            "organization_id",
            "milestone_id",
            "recorded_at",
        ),
    )


class FactoryIncidentModel(Base):
    """Tenant-scoped projection of one incident from a failed execution receipt.

    The identity (which execution, which receipt, which candidate) is copied
    once from the immutable receipt at registration and never changes; only
    ``status`` and ``lifecycle_version`` move, and every move is mirrored in
    the append-only transition log (see ``FactoryIncidentTransitionModel``).
    """

    __tablename__ = "factory_incidents"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(128), nullable=False)
    receipt_id: Mapped[str] = mapped_column(String(64), nullable=False)
    milestone_id: Mapped[str] = mapped_column(String(128), nullable=False)
    receipt_manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_tree_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    lifecycle_version: Mapped[int] = mapped_column(Integer, nullable=False)
    registered_by: Mapped[str] = mapped_column(String(128), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "execution_id", name="uq_factory_incident_execution"
        ),
        ForeignKeyConstraint(
            ["organization_id", "milestone_id"],
            ["factory_milestones.organization_id", "factory_milestones.milestone_id"],
            name="fk_factory_incident_milestone_org",
        ),
        Index(
            "ix_factory_incidents_milestone",
            "organization_id",
            "milestone_id",
            "registered_at",
        ),
        Index(
            "ix_factory_incidents_status",
            "organization_id",
            "status",
            "registered_at",
        ),
    )


class FactoryIncidentTransitionModel(Base):
    """One append-only, versioned step in an incident's lifecycle history."""

    __tablename__ = "factory_incident_transitions"
    transition_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    organization_id: Mapped[str] = mapped_column(String(128), nullable=False)
    incident_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    note: Mapped[str] = mapped_column(String(2000), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "incident_id",
            "seq",
            name="uq_factory_incident_transition_seq",
        ),
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["factory_incidents.organization_id", "factory_incidents.incident_id"],
            name="fk_factory_incident_transition_incident_org",
        ),
    )


class FactoryAgentLogModel(Base):
    """A content-addressed agent log entry (prompt, stream, diff, test output)."""

    __tablename__ = "factory_agent_logs"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class FactoryCommandModel(Base):
    """A board decision or run command for a milestone, carried out by the worker.

    The board records it in the GUI; the worker on the worker host, where git
    and the agents are, claims it, carries it out and records the outcome.
    """

    __tablename__ = "factory_commands"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    command_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    milestone_id: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    requested_by: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(128))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        Index(
            "ix_factory_commands_queue",
            "organization_id",
            "status",
            "requested_at",
        ),
    )


class RequirementVersionModel(Base):
    """A version of a DOR project's requirements: a draft or an approved baseline.

    Decision 49. An approved version is never changed; a change is a new
    version based on it. The board's decision is recorded on the version.
    """

    __tablename__ = "requirement_versions"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    based_on: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    change_request: Mapped[str | None] = mapped_column(String(128))
    spec: Mapped[dict] = mapped_column(JSON, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    readiness: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_by: Mapped[str | None] = mapped_column(String(128))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(128))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        Index(
            "ix_requirement_versions_status",
            "organization_id",
            "project_id",
            "status",
        ),
    )


class ChangeRequestModel(Base):
    """A proposed change of a project's requirements, from DOR or Redmine.

    Decided in DOR (decisions 44 and 49). ``reported`` is the last status
    told back to the source (Redmine), so a change is reported once.
    """

    __tablename__ = "change_requests"
    organization_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    requirement_version: Mapped[int | None] = mapped_column(Integer)
    requested_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(128))
    decision_note: Mapped[str | None] = mapped_column(Text)
    reported: Mapped[str | None] = mapped_column(String(16))
    __table_args__ = (
        UniqueConstraint("organization_id", "source", "external_ref", name="uq_change_request_external"),
        Index("ix_change_requests_project", "organization_id", "project_id", "status"),
    )
