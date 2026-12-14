"""Migration 051 binds repair verification to the delivered repair candidate."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_repair_candidate_binding_migration_is_reversible(tmp_path) -> None:
    database = tmp_path / "repair-candidate-binding.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{database}")
    engine = create_engine(cfg.get_main_option("sqlalchemy.url"))

    command.upgrade(cfg, "051_repair_candidate_binding")

    columns = {
        column["name"]
        for column in inspect(engine).get_columns("factory_repair_assignments")
    }
    assert "repair_candidate_commit_sha" in columns
    assert "repair_candidate_tree_sha" in columns

    command.downgrade(cfg, "050_repair_candidate_tree")

    columns = {
        column["name"]
        for column in inspect(engine).get_columns("factory_repair_assignments")
    }
    assert "repair_candidate_commit_sha" not in columns
    assert "repair_candidate_tree_sha" not in columns
