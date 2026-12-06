"""Destruction protection for bot deliveries (D3, GAP-50)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from domain.factory_work import WriteScope
from services.destruction_protection import (
    DestructionProtectionError,
    assert_no_protected_paths,
    protection_reason,
    violations,
)
from services.factory_workspace import FactoryWorkspaceError, FactoryWorkspaceManager


def test_the_runtime_database_and_database_files_are_protected() -> None:
    assert protection_reason("dor_runtime.db") == "the runtime database"
    for path in ("data/dor.db", "backups/dump.sqlite", "state/kv.sqlite3"):
        assert protection_reason(path) == "a database file", path


def test_secret_material_is_protected() -> None:
    for path in ("secrets/server.pem", "keys/deploy.key", ".env", ".env.production"):
        assert protection_reason(path) == "secret material", path
    # A documented example is code, not a secret... but still env-file
    # territory: fail closed, a human changes it.
    assert protection_reason(".env.example") == "secret material"


def test_the_factory_itself_is_protected() -> None:
    assert protection_reason(".git/config") == "git internals"
    assert protection_reason(".github/workflows/ci.yml") == "the factory's CI and gates"
    assert protection_reason("ci/typecheck/mypy_baseline.txt") == (
        "the factory's CI and gates"
    )
    assert protection_reason("AGENTS.md") == "a critical factory file"
    assert protection_reason("requirements.lock") == "a critical factory file"
    assert protection_reason("SECURITY.md") == "a critical factory file"
    assert protection_reason("docs/plan/FAERDIGGOERELSESPLAN_V3.md") == (
        "the governing plan documents"
    )


def test_ordinary_delivery_paths_are_free() -> None:
    assert violations(
        (
            "src/rules/store.py",
            "tests/rules/test_store.py",
            "contracts/rules.py",
            "docs/api-endpoint-inventory.json",
            "README.md",
        )
    ) == ()
    assert protection_reason("src/keyring.py") is None


def test_violations_are_sorted_and_the_assertion_names_them_all() -> None:
    paths = ("ci/gate.yml", ".env", "dor_runtime.db")
    assert violations(paths) == (".env", "ci/gate.yml", "dor_runtime.db")
    with pytest.raises(DestructionProtectionError, match="protected paths") as excinfo:
        assert_no_protected_paths(paths)
    message = str(excinfo.value)
    assert "the runtime database" in message
    assert "secret material" in message
    assert "the factory's CI and gates" in message
    assert_no_protected_paths(("src/app.py",))


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=path, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def repository(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.test")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("VALUE = 1\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    return root, git(root, "rev-parse", "HEAD")


def test_no_write_scope_can_allow_a_protected_path(tmp_path: Path) -> None:
    """GAP-50: the policy is outside the write scope, not a denied_paths entry."""
    root, base = repository(tmp_path)
    manager = FactoryWorkspaceManager(root)
    workspace = manager.create(
        execution_id="exec-d3d", candidate_id="candidate-d3d", base_sha=base
    )
    (workspace.path / "dor_runtime.db").write_text("PRAGMA journal_mode;\n")
    git(workspace.path, "add", ".")
    git(workspace.path, "commit", "-m", "the bot exfiltrates the runtime database")
    # The scope explicitly allows everything - the protection does not care.
    with pytest.raises(FactoryWorkspaceError, match="protected path") as excinfo:
        manager.attest(workspace, WriteScope(("dor_runtime.db", "src")))
    assert "the runtime database" in str(excinfo.value)
    manager.cleanup(workspace)


def test_deleting_a_critical_file_is_blocked_too(tmp_path: Path) -> None:
    root, base = repository(tmp_path)
    (root / "SECURITY.md").write_text("report vulnerabilities here\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "security policy")
    new_base = git(root, "rev-parse", "HEAD")
    manager = FactoryWorkspaceManager(root)
    workspace = manager.create(
        execution_id="exec-d3e", candidate_id="candidate-d3e", base_sha=new_base
    )
    git(workspace.path, "rm", "-q", "SECURITY.md")
    git(workspace.path, "commit", "-m", "delete the security policy")
    with pytest.raises(FactoryWorkspaceError, match="protected path") as excinfo:
        manager.attest(workspace, WriteScope(("src",)))
    assert "a critical factory file" in str(excinfo.value)
    manager.cleanup(workspace)
