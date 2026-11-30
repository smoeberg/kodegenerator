"""Factory commands: board decisions and run commands for the worker.

Revision ID: 038_factory_commands
Revises: 037_factory_runs
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "038_factory_commands"
down_revision = "037_factory_runs"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLE = "factory_commands"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("command_id", sa.String(64), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(128), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("claimed_by", sa.String(128), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("organization_id", "command_id"),
    )
    op.create_index(
        "ix_factory_commands_queue",
        TABLE,
        ["organization_id", "status", "requested_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        predicate = (
            "organization_id = nullif(current_setting('dor.organization_id', true), '')"
        )
        op.execute(f'ALTER TABLE "{TABLE}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY "{POLICY}" ON "{TABLE}" '
            f"USING ({predicate}) WITH CHECK ({predicate})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(sa.text(f'SELECT COUNT(*) FROM "{TABLE}"')).scalar_one():
        raise RuntimeError(f"cannot downgrade: {TABLE} contains rows")
    if bind.dialect.name == "postgresql":
        op.execute(f'DROP POLICY IF EXISTS "{POLICY}" ON "{TABLE}"')
        op.execute(f'ALTER TABLE "{TABLE}" NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE}" DISABLE ROW LEVEL SECURITY')
    op.drop_index("ix_factory_commands_queue", table_name=TABLE)
    op.drop_table(TABLE)
