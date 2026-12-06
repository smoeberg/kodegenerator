"""Ownership and privilege registry per bot (GAP-26/27/28/45).

Revision ID: 042_bot_ownership_policy
Revises: 041_factory_execution_receipts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "042_bot_ownership_policy"
down_revision = "041_factory_execution_receipts"
branch_labels = None
depends_on = None
TABLE = "bot_profiles"
COLUMN = "ownership_policy"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, COLUMN)
