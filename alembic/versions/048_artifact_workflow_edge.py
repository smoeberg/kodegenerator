"""Authoritative workflow edge on artifact acceptances and delivery certificates.

Revision ID: 048_artifact_workflow_edge
Revises: 047_receipt_workflow_edge
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "048_artifact_workflow_edge"
down_revision = "047_receipt_workflow_edge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "artifact_acceptances",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_artifact_acceptances_workflow_id",
        "artifact_acceptances",
        ["workflow_id"],
    )
    op.add_column(
        "delivery_certificates",
        sa.Column("workflow_id", sa.String(128), nullable=True),
    )
    op.create_index(
        "ix_delivery_certificates_workflow_id",
        "delivery_certificates",
        ["workflow_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_delivery_certificates_workflow_id", table_name="delivery_certificates"
    )
    op.drop_column("delivery_certificates", "workflow_id")
    op.drop_index(
        "ix_artifact_acceptances_workflow_id", table_name="artifact_acceptances"
    )
    op.drop_column("artifact_acceptances", "workflow_id")
