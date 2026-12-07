"""Tenant-scoped incident diagnoses and controlled repair assignments.

Revision ID: 044_factory_self_repair
Revises: 043_factory_incidents
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "044_factory_self_repair"
down_revision = "043_factory_incidents"
branch_labels = None
depends_on = None
POLICY = "dor_tenant_isolation"
DIAGNOSES = "factory_incident_diagnoses"
ASSIGNMENTS = "factory_repair_assignments"


def upgrade() -> None:
    op.create_table(
        DIAGNOSES,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("diagnosis_id", sa.String(64), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("execution_id", sa.String(128), nullable=False),
        sa.Column("receipt_id", sa.String(64), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("evidence", sa.String(2000), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("requires_human", sa.Boolean(), nullable=False),
        sa.Column("acceptance_tests", sa.Text(), nullable=False),
        sa.Column("diagnosis_sha256", sa.String(64), nullable=False),
        sa.Column("diagnosed_by", sa.String(128), nullable=False),
        sa.Column("diagnosed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "diagnosis_id"),
        sa.UniqueConstraint(
            "organization_id",
            "incident_id",
            "diagnosis_sha256",
            name="uq_factory_diagnosis_verdict",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["factory_incidents.organization_id", "factory_incidents.incident_id"],
            name="fk_factory_diagnosis_incident_org",
        ),
    )
    op.create_index(
        "ix_factory_diagnoses_incident",
        DIAGNOSES,
        ["organization_id", "incident_id", "diagnosed_at"],
    )
    op.create_table(
        ASSIGNMENTS,
        sa.Column("organization_id", sa.String(128), nullable=False),
        sa.Column("assignment_id", sa.String(64), nullable=False),
        sa.Column("incident_id", sa.String(64), nullable=False),
        sa.Column("diagnosis_id", sa.String(64), nullable=False),
        sa.Column("diagnosis_sha256", sa.String(64), nullable=False),
        sa.Column("milestone_id", sa.String(128), nullable=False),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("failed_commit_sha", sa.String(64), nullable=False),
        sa.Column("acceptance_tests", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("lifecycle_version", sa.Integer(), nullable=False),
        sa.Column("repair_producer", sa.String(64), nullable=False),
        sa.Column("verifier_producer", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("verified_by", sa.String(128), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("evidence_receipt_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "assignment_id"),
        sa.UniqueConstraint(
            "organization_id",
            "assignment_id",
            name="uq_factory_repair_assignment_id",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["factory_incidents.organization_id", "factory_incidents.incident_id"],
            name="fk_factory_repair_incident_org",
        ),
    )
    op.create_index(
        "ix_factory_repair_assignments_milestone",
        ASSIGNMENTS,
        ["organization_id", "milestone_id", "created_at"],
    )
    op.create_index(
        "ix_factory_repair_assignments_status",
        ASSIGNMENTS,
        ["organization_id", "status", "created_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        predicate = (
            "organization_id = nullif(current_setting('dor.organization_id', true), '')"
        )
        for table in (DIAGNOSES, ASSIGNMENTS):
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY "{POLICY}" ON "{table}" '
                f"USING ({predicate}) WITH CHECK ({predicate})"
            )


def downgrade() -> None:
    bind = op.get_bind()
    for table in (ASSIGNMENTS, DIAGNOSES):
        if bind.execute(sa.text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one():
            raise RuntimeError(f"cannot downgrade: {table} contains rows")
    if bind.dialect.name == "postgresql":
        for table in (ASSIGNMENTS, DIAGNOSES):
            op.execute(f'DROP POLICY IF EXISTS "{POLICY}" ON "{table}"')
            op.execute(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY')
    op.drop_index(
        "ix_factory_repair_assignments_status", table_name=ASSIGNMENTS
    )
    op.drop_index(
        "ix_factory_repair_assignments_milestone", table_name=ASSIGNMENTS
    )
    op.drop_table(ASSIGNMENTS)
    op.drop_index("ix_factory_diagnoses_incident", table_name=DIAGNOSES)
    op.drop_table(DIAGNOSES)
