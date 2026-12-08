"""Migration 047 adds a nullable authoritative workflow edge to receipts."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_receipt_workflow_edge_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "receipt-workflow-edge.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "047_receipt_workflow_edge")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("task_executions")
    }
    assert "workflow_id" in columns
    indexes = {
        index["name"]
        for index in inspect(engine).get_indexes("task_executions")
    }
    assert "ix_task_executions_workflow_id" in indexes

    command.downgrade(cfg, "046_worker_heartbeat")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("task_executions")
    }
    assert "workflow_id" not in columns
