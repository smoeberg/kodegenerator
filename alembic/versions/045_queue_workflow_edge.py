"""Authoritative workflow edge on durable queue messages.

Revision ID: 045_queue_workflow_edge
Revises: 044_factory_self_repair
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "045_queue_workflow_edge"
down_revision = "044_factory_self_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runtime_queue_messages",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_runtime_queue_messages_workflow_id",
        "runtime_queue_messages",
        ["workflow_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_runtime_queue_messages_workflow_id",
        table_name="runtime_queue_messages",
    )
    op.drop_column("runtime_queue_messages", "workflow_id")
