"""Requirement versions: drafts and approved baselines per DOR project.

Revision ID: 039_requirement_versions
Revises: 038_factory_commands

Decision 49: a project's requirements are versioned. A draft is changed
until it is submitted; the board approves a version that the requirements
validator finds ready, and it becomes the project's baseline. An approved
version is never changed; a change is a new version based on it.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "039_requirement_versions"
down_revision = "038_factory_commands"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLE = "requirement_versions"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("based_on", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("change_request", sa.String(128), nullable=True),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("readiness", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_by", sa.String(128), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.String(128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("organization_id", "project_id", "version"),
    )
    op.create_index(
        "ix_requirement_versions_status",
        TABLE,
        ["organization_id", "project_id", "status"],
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
    op.drop_index("ix_requirement_versions_status", table_name=TABLE)
    op.drop_table(TABLE)
