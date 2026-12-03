"""Tests for persistent per-bot workspaces (D1, GAP-01/06)."""

import subprocess
from pathlib import Path

import pytest

from services.bot_workspace import BotWorkspaceError, BotWorkspaceManager


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# base\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo_dir, check=True, capture_output=True)
    return repo_dir


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> BotWorkspaceManager:
    return BotWorkspaceManager(repo, root=tmp_path / "workspaces")


def test_ensure_creates_worktree_at_stable_path(repo: Path, manager: BotWorkspaceManager) -> None:
    path = manager.ensure("bot1", "proj1", "main")
    assert path == manager.root / "bot1" / "proj1"
    assert (path / "README.md").read_text(encoding="utf-8") == "# base\n"
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=path, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert branch == "bot/bot1/proj1"


def test_ensure_reuses_and_resets_across_runs(repo: Path, manager: BotWorkspaceManager) -> None:
    first = manager.ensure("bot1", "proj1", "main")
    (first / "README.md").write_text("# drifted\n", encoding="utf-8")
    (first / "stray.txt").write_text("leftover\n", encoding="utf-8")

    second = manager.ensure("bot1", "proj1", "main")
    assert second == first
    assert (second / "README.md").read_text(encoding="utf-8") == "# base\n"
    assert not (second / "stray.txt").exists()


def test_release_removes_and_is_idempotent(repo: Path, manager: BotWorkspaceManager) -> None:
    path = manager.ensure("bot1", "proj1", "main")
    manager.release("bot1", "proj1")
    assert not path.exists()
    manager.release("bot1", "proj1")
    assert not path.exists()


def test_refuses_foreign_directory_at_workspace_path(
    repo: Path, manager: BotWorkspaceManager
) -> None:
    hostile = manager.root / "bot1" / "proj1"
    hostile.mkdir(parents=True)
    (hostile / "unrelated.txt").write_text("not a worktree\n", encoding="utf-8")
    with pytest.raises(BotWorkspaceError, match="fail-closed"):
        manager.ensure("bot1", "proj1", "main")


def test_refuses_unsafe_identifiers(manager: BotWorkspaceManager) -> None:
    with pytest.raises(BotWorkspaceError, match="invalid bot"):
        manager.ensure("../escape", "proj1", "main")
    with pytest.raises(BotWorkspaceError, match="invalid project"):
        manager.ensure("bot1", "a b", "main")


def test_refuses_unknown_base_ref(repo: Path, manager: BotWorkspaceManager) -> None:
    manager.ensure("bot1", "proj1", "main")
    with pytest.raises(BotWorkspaceError):
        manager.ensure("bot1", "proj1", "0" * 40 + "x")
    manager.release("bot1", "proj1")
