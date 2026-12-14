"""Persist the pipeline edge on factory execution receipts and incidents.

Revision ID: 051_execution_workflow_edge
Revises: 050_repair_candidate_tree
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "051_execution_workflow_edge"
down_revision = "050_repair_candidate_tree"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "factory_execution_receipts",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.add_column(
        "factory_incidents",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_factory_execution_receipts_workflow",
        "factory_execution_receipts",
        ["organization_id", "workflow_id", "recorded_at"],
    )
    op.create_index(
        "ix_factory_incidents_workflow",
        "factory_incidents",
        ["organization_id", "workflow_id", "registered_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_factory_incidents_workflow", table_name="factory_incidents"
    )
    op.drop_index(
        "ix_factory_execution_receipts_workflow",
        table_name="factory_execution_receipts",
    )
    op.drop_column("factory_incidents", "workflow_id")
    op.drop_column("factory_execution_receipts", "workflow_id")
