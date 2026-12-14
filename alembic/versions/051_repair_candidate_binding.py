"""Bind repair verification to the delivered repair candidate.

Revision ID: 051_repair_candidate_binding
Revises: 050_repair_candidate_tree
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "051_repair_candidate_binding"
down_revision = "050_repair_candidate_tree"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "factory_repair_assignments",
        sa.Column("repair_candidate_commit_sha", sa.String(40), nullable=True),
    )
    op.add_column(
        "factory_repair_assignments",
        sa.Column("repair_candidate_tree_sha", sa.String(40), nullable=True),
    )


def downgrade() -> None:
    op.drop_column(
        "factory_repair_assignments", "repair_candidate_tree_sha"
    )
    op.drop_column(
        "factory_repair_assignments", "repair_candidate_commit_sha"
    )
