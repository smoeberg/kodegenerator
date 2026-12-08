"""Persist authoritative pipeline workflow links on durable queue messages.

Revision ID: 045_queue_workflow_link
Revises: 044_factory_self_repair
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "045_queue_workflow_link"
down_revision = "044_factory_self_repair"
branch_labels = None
depends_on = None

TABLE = "runtime_queue_messages"
INDEX = "ix_runtime_queue_messages_org_workflow"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("workflow_id", sa.String(128), nullable=True))
    op.create_index(INDEX, TABLE, ["organization_id", "workflow_id"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, "workflow_id")
