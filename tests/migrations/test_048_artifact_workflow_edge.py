"""Migration 048 adds a nullable authoritative workflow edge to artifacts."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_artifact_workflow_edge_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "artifact-workflow-edge.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "048_artifact_workflow_edge")

    acceptance_columns = {
        column["name"]
        for column in inspect(engine).get_columns("artifact_acceptances")
    }
    assert "workflow_id" in acceptance_columns
    acceptance_indexes = {
        index["name"]
        for index in inspect(engine).get_indexes("artifact_acceptances")
    }
    assert "ix_artifact_acceptances_workflow_id" in acceptance_indexes

    certificate_columns = {
        column["name"]
        for column in inspect(engine).get_columns("delivery_certificates")
    }
    assert "workflow_id" in certificate_columns
    certificate_indexes = {
        index["name"]
        for index in inspect(engine).get_indexes("delivery_certificates")
    }
    assert "ix_delivery_certificates_workflow_id" in certificate_indexes

    command.downgrade(cfg, "047_receipt_workflow_edge")

    acceptance_columns = {
        column["name"]
        for column in inspect(engine).get_columns("artifact_acceptances")
    }
    assert "workflow_id" not in acceptance_columns
    certificate_columns = {
        column["name"]
        for column in inspect(engine).get_columns("delivery_certificates")
    }
    assert "workflow_id" not in certificate_columns
