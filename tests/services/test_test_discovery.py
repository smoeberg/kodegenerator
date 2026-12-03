"""Tests for project test-command discovery (D1, GAP-17)."""

from pathlib import Path

from services.test_discovery import discover_tests


def test_discovers_makefile_test_target(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("install:\n\tpip install .\ntest:\n\tpytest\n")
    command = discover_tests(tmp_path)
    assert command is not None
    assert command.argv == ("make", "test")
    assert "Makefile" in command.source


def test_discovers_pytest_ini(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    command = discover_tests(tmp_path)
    assert command is not None
    assert command.argv == ("python", "-m", "pytest")


def test_discovers_pytest_in_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-q'\n")
    command = discover_tests(tmp_path)
    assert command is not None
    assert command.argv == ("python", "-m", "pytest")


def test_discovers_npm_test_script(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    command = discover_tests(tmp_path)
    assert command is not None
    assert command.argv == ("npm", "test")


def test_makefile_wins_over_pytest_marker(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test:\n\tpython -m pytest -q\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    command = discover_tests(tmp_path)
    assert command is not None
    assert command.argv == ("make", "test")


def test_returns_none_without_markers(tmp_path: Path) -> None:
    assert discover_tests(tmp_path) is None


def test_returns_none_for_missing_root(tmp_path: Path) -> None:
    assert discover_tests(tmp_path / "does-not-exist") is None
