"""Migration 042: the ownership and privilege registry per bot (GAP-45)."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_ownership_policy_migration_adds_and_removes_the_column(tmp_path) -> None:
    db = tmp_path / "catalog.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "042_bot_ownership_policy")
    columns = {column["name"] for column in inspect(engine).get_columns("bot_profiles")}
    assert "ownership_policy" in columns

    command.downgrade(cfg, "041_factory_execution_receipts")
    columns = {column["name"] for column in inspect(engine).get_columns("bot_profiles")}
    assert "ownership_policy" not in columns
