"""Migration 046 persists worker heartbeats (last instance and timestamp)."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_worker_heartbeat_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "worker-heartbeat.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "046_worker_heartbeat")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("worker_service_identities")
    }
    assert "last_instance_id" in columns
    assert "last_seen_at" in columns

    command.downgrade(cfg, "045_queue_workflow_edge")
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("worker_service_identities")
    }
    assert "last_instance_id" not in columns
    assert "last_seen_at" not in columns
