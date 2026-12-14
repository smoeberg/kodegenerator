"""Bind repair verification to the failed candidate tree.

Revision ID: 050_repair_candidate_tree_binding
Revises: 049_agent_log_workflow_edge
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "050_repair_candidate_tree_binding"
down_revision = "049_agent_log_workflow_edge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "factory_repair_assignments",
        sa.Column("failed_tree_sha", sa.String(40), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE factory_repair_assignments
            SET failed_tree_sha = (
                SELECT candidate_tree_sha
                FROM factory_incidents
                WHERE factory_incidents.organization_id =
                      factory_repair_assignments.organization_id
                  AND factory_incidents.incident_id =
                      factory_repair_assignments.incident_id
            )
            WHERE failed_tree_sha IS NULL
            """
        )
    )


def downgrade() -> None:
    op.drop_column("factory_repair_assignments", "failed_tree_sha")
