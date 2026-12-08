"""Persisted worker heartbeats: last seen instance and timestamp.

Revision ID: 046_worker_heartbeat
Revises: 045_queue_workflow_edge
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "046_worker_heartbeat"
down_revision = "045_queue_workflow_edge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "worker_service_identities",
        sa.Column("last_instance_id", sa.String(128), nullable=True),
    )
    op.add_column(
        "worker_service_identities",
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("worker_service_identities", "last_seen_at")
    op.drop_column("worker_service_identities", "last_instance_id")
