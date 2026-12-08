"""Authoritative workflow edge on task execution receipts.

Revision ID: 047_receipt_workflow_edge
Revises: 046_worker_heartbeat
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "047_receipt_workflow_edge"
down_revision = "046_worker_heartbeat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "task_executions",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_task_executions_workflow_id",
        "task_executions",
        ["workflow_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_task_executions_workflow_id", table_name="task_executions")
    op.drop_column("task_executions", "workflow_id")
