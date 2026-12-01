"""Tenant-scoped incidents created from immutable failed execution receipts.

Revision ID: 042_factory_incidents
Revises: 041_factory_execution_receipts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "042_factory_incidents"
down_revision = "041_factory_execution_receipts"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLES = ("factory_incidents", "factory_incident_transitions")


def upgrade() -> None:
    op.create_table(
        "factory_incidents",
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("execution_id", sa.String(128), nullable=False),
        sa.Column("receipt_id", sa.String(64), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("candidate_commit_sha", sa.String(40), nullable=False),
        sa.Column("candidate_tree_sha", sa.String(40), nullable=False),
        sa.Column("receipt_manifest_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "incident_id"),
        sa.UniqueConstraint(
            "organization_id", "execution_id", name="uq_factory_incident_execution"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "receipt_id"],
            ["factory_execution_receipts.organization_id",
             "factory_execution_receipts.receipt_id"],
            name="fk_factory_incident_receipt_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "milestone_id"],
            ["factory_milestones.organization_id", "factory_milestones.milestone_id"],
            name="fk_factory_incident_milestone_org",
        ),
    )
    op.create_index(
        "ix_factory_incidents_milestone_status",
        "factory_incidents",
        ["organization_id", "milestone_id", "status"],
    )
    op.create_table(
        "factory_incident_transitions",
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("transition_id", sa.String(64), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.String(32), nullable=True),
        sa.Column("to_status", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "transition_id"),
        sa.UniqueConstraint(
            "organization_id", "incident_id", "version",
            name="uq_factory_incident_transition_version",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["factory_incidents.organization_id", "factory_incidents.incident_id"],
            name="fk_factory_incident_transition_incident_org",
        ),
    )
    op.create_index(
        "ix_factory_incident_transitions_incident",
        "factory_incident_transitions",
        ["organization_id", "incident_id", "version"],
    )

    if op.get_bind().dialect.name == "postgresql":
        predicate = (
            "organization_id = nullif(current_setting('dor.organization_id', true), '')"
        )
        for table in TABLES:
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY "{POLICY}" ON "{table}" '
                f"USING ({predicate}) WITH CHECK ({predicate})"
            )


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        if bind.execute(sa.text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one():
            raise RuntimeError(f"cannot downgrade: {table} contains rows")
    if bind.dialect.name == "postgresql":
        for table in reversed(TABLES):
            op.execute(f'DROP POLICY IF EXISTS "{POLICY}" ON "{table}"')
            op.execute(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY')
    op.drop_index(
        "ix_factory_incident_transitions_incident",
        table_name="factory_incident_transitions",
    )
    op.drop_table("factory_incident_transitions")
    op.drop_index(
        "ix_factory_incidents_milestone_status", table_name="factory_incidents"
    )
    op.drop_table("factory_incidents")
