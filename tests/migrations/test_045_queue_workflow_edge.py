"""Migration 045 adds a nullable authoritative workflow edge to queue rows."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_queue_workflow_edge_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "queue-workflow-edge.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "045_queue_workflow_edge")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("runtime_queue_messages")
    }
    assert "workflow_id" in columns
    indexes = {
        index["name"]
        for index in inspect(engine).get_indexes("runtime_queue_messages")
    }
    assert "ix_runtime_queue_messages_workflow_id" in indexes

    command.downgrade(cfg, "044_factory_self_repair")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("runtime_queue_messages")
    }
    assert "workflow_id" not in columns
