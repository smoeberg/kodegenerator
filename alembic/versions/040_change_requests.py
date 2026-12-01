"""Change requests: proposed changes of a project's requirements.

Revision ID: 040_change_requests
Revises: 039_requirement_versions

Decision 44 and 49: a change of the requirements is asked for in DOR or in
Redmine's change-request tracker, and decided in DOR. A request the board
takes in becomes (part of) a new draft version of the requirements; it is
settled when that version is approved or rejected.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "040_change_requests"
down_revision = "039_requirement_versions"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
TABLE = "change_requests"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("external_ref", sa.String(128), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requirement_version", sa.Integer(), nullable=True),
        sa.Column("requested_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(128), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("reported", sa.String(16), nullable=True),
        sa.PrimaryKeyConstraint("organization_id", "request_id"),
        sa.UniqueConstraint("organization_id", "source", "external_ref", name="uq_change_request_external"),
    )
    op.create_index("ix_change_requests_project", TABLE, ["organization_id", "project_id", "status"])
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
    op.drop_index("ix_change_requests_project", table_name=TABLE)
    op.drop_table(TABLE)
