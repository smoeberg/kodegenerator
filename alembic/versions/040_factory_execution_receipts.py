"""Immutable tenant-scoped factory execution receipts.

Revision ID: 040_factory_execution_receipts
Revises: 038_factory_commands
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "040_factory_execution_receipts"
down_revision = "039_requirement_versions"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLE = "factory_execution_receipts"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("receipt_id", sa.String(64), nullable=False),
        sa.Column("execution_id", sa.String(128), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("recorded_by", sa.String(128), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "receipt_id"),
        sa.UniqueConstraint(
            "organization_id", "execution_id", name="uq_factory_receipt_execution"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "milestone_id"],
            ["factory_milestones.organization_id", "factory_milestones.milestone_id"],
            name="fk_factory_receipt_milestone_org",
        ),
    )
    op.create_index(
        "ix_factory_execution_receipts_milestone",
        TABLE,
        ["organization_id", "milestone_id", "recorded_at"],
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
    op.drop_index("ix_factory_execution_receipts_milestone", table_name=TABLE)
    op.drop_table(TABLE)
