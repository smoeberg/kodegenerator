"""Authoritative workflow edge on the content-addressed agent logs.

Revision ID: 049_agent_log_workflow_edge
Revises: 048_artifact_workflow_edge
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "049_agent_log_workflow_edge"
down_revision = "048_artifact_workflow_edge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "factory_agent_logs",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_factory_agent_logs_workflow_id",
        "factory_agent_logs",
        ["workflow_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_factory_agent_logs_workflow_id", table_name="factory_agent_logs"
    )
    op.drop_column("factory_agent_logs", "workflow_id")
