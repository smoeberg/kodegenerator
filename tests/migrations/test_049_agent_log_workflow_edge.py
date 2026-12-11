"""Migration 049 adds a nullable authoritative workflow edge to agent logs."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_agent_log_workflow_edge_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "agent-log-workflow-edge.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "049_agent_log_workflow_edge")

    columns = {
        column["name"] for column in inspect(engine).get_columns("factory_agent_logs")
    }
    assert "workflow_id" in columns
    indexes = {
        index["name"] for index in inspect(engine).get_indexes("factory_agent_logs")
    }
    assert "ix_factory_agent_logs_workflow_id" in indexes

    command.downgrade(cfg, "048_artifact_workflow_edge")

    columns = {
        column["name"] for column in inspect(engine).get_columns("factory_agent_logs")
    }
    assert "workflow_id" not in columns
