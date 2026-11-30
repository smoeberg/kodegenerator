"""Factory runs: milestone state, event log and agent logs, tenant-scoped.

Revision ID: 037_factory_runs
Revises: 036_runtime_settings
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "037_factory_runs"
down_revision = "036_runtime_settings"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLES = ("factory_milestones", "factory_events", "factory_agent_logs")


def upgrade() -> None:
    op.create_table(
        "factory_milestones",
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "milestone_id"),
    )
    op.create_table(
        "factory_events",
        sa.Column("event_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("sprint", sa.Integer(), nullable=True),
        sa.Column("package_id", sa.String(128), nullable=True),
        sa.Column("role", sa.String(64), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_factory_events_milestone",
        "factory_events",
        ["organization_id", "milestone_id", "event_id"],
    )
    op.create_table(
        "factory_agent_logs",
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "digest"),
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
    for table in reversed(TABLES):
        if bind.dialect.name == "postgresql":
            op.execute(f'DROP POLICY IF EXISTS "{POLICY}" ON "{table}"')
            op.execute(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY')
    op.drop_index("ix_factory_events_milestone", table_name="factory_events")
    op.drop_table("factory_agent_logs")
    op.drop_table("factory_events")
    op.drop_table("factory_milestones")
