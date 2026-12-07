"""Tenant-scoped factory incidents from failed execution receipts.

Revision ID: 043_factory_incidents
Revises: 042_bot_ownership_policy
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "043_factory_incidents"
down_revision = "042_bot_ownership_policy"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
INCIDENTS = "factory_incidents"
TRANSITIONS = "factory_incident_transitions"


def upgrade() -> None:
    op.create_table(
        INCIDENTS,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("execution_id", sa.String(128), nullable=False),
        sa.Column("receipt_id", sa.String(64), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("receipt_manifest_sha256", sa.String(64), nullable=False),
        sa.Column("candidate_commit_sha", sa.String(64), nullable=False),
        sa.Column("candidate_tree_sha", sa.String(64), nullable=False),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("summary", sa.String(512), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("lifecycle_version", sa.Integer(), nullable=False),
        sa.Column("registered_by", sa.String(128), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "incident_id"),
        sa.UniqueConstraint(
            "organization_id", "execution_id", name="uq_factory_incident_execution"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "milestone_id"],
            ["factory_milestones.organization_id", "factory_milestones.milestone_id"],
            name="fk_factory_incident_milestone_org",
        ),
    )
    op.create_index(
        "ix_factory_incidents_milestone",
        INCIDENTS,
        ["organization_id", "milestone_id", "registered_at"],
    )
    op.create_index(
        "ix_factory_incidents_status",
        INCIDENTS,
        ["organization_id", "status", "registered_at"],
    )
    op.create_table(
        TRANSITIONS,
        sa.Column("transition_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.String(16), nullable=True),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("note", sa.String(2000), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("transition_id"),
        sa.UniqueConstraint(
            "organization_id",
            "incident_id",
            "seq",
            name="uq_factory_incident_transition_seq",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["factory_incidents.organization_id", "factory_incidents.incident_id"],
            name="fk_factory_incident_transition_incident_org",
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        predicate = (
            "organization_id = nullif(current_setting('dor.organization_id', true), '')"
        )
        for table in (INCIDENTS, TRANSITIONS):
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY "{POLICY}" ON "{table}" '
                f"USING ({predicate}) WITH CHECK ({predicate})"
            )


def downgrade() -> None:
    bind = op.get_bind()
    for table in (TRANSITIONS, INCIDENTS):
        if bind.execute(sa.text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one():
            raise RuntimeError(f"cannot downgrade: {table} contains rows")
    if bind.dialect.name == "postgresql":
        for table in (TRANSITIONS, INCIDENTS):
            op.execute(f'DROP POLICY IF EXISTS "{POLICY}" ON "{table}"')
            op.execute(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY')
    op.drop_table(TRANSITIONS)
    op.drop_index("ix_factory_incidents_status", table_name=INCIDENTS)
    op.drop_index("ix_factory_incidents_milestone", table_name=INCIDENTS)
    op.drop_table(INCIDENTS)
