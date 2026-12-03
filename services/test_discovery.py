"""Discover how a checked-out project tests itself (D1, GAP-17).

The executor must not guess a project's test command. The command is
derived from the project's own markers in a fixed precedence order:

1. a ``Makefile`` with a ``test`` target      -> ``make test``
2. ``pytest.ini``                             -> ``python -m pytest``
3. ``pyproject.toml`` with ``[tool.pytest``   -> ``python -m pytest``
4. ``setup.cfg`` with ``[tool:pytest]``       -> ``python -m pytest``
5. ``package.json`` with a ``test`` script    -> ``npm test``

If no marker matches, ``None`` is returned: the caller decides (for
example by asking the operator) — the discovery never invents a command.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TestCommand:
    """A concrete test command derived from a project marker."""

    argv: tuple[str, ...]
    source: str


def _has_makefile_test_target(makefile: Path) -> bool:
    try:
        for line in makefile.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped == "test:" or stripped.startswith("test:"):
                return True
    except OSError:
        return False
    return False


def _pyproject_declares_pytest(pyproject: Path) -> bool:
    try:
        return "[tool.pytest" in pyproject.read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False


def _setup_cfg_declares_pytest(setup_cfg: Path) -> bool:
    try:
        return "[tool:pytest]" in setup_cfg.read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False


def _package_json_has_test_script(package_json: Path) -> bool:
    try:
        document = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    scripts = document.get("scripts") if isinstance(document, dict) else None
    return isinstance(scripts, dict) and bool(scripts.get("test"))


def discover_tests(root: Path | str) -> TestCommand | None:
    """Return the project's test command, or ``None`` when undiscoverable."""
    project = Path(root)
    if not project.is_dir():
        return None

    makefile = project / "Makefile"
    if makefile.is_file() and _has_makefile_test_target(makefile):
        return TestCommand(argv=("make", "test"), source="Makefile: test target")

    if (project / "pytest.ini").is_file():
        return TestCommand(argv=("python", "-m", "pytest"), source="pytest.ini")

    pyproject = project / "pyproject.toml"
    if pyproject.is_file() and _pyproject_declares_pytest(pyproject):
        return TestCommand(
            argv=("python", "-m", "pytest"), source="pyproject.toml: [tool.pytest]"
        )

    setup_cfg = project / "setup.cfg"
    if setup_cfg.is_file() and _setup_cfg_declares_pytest(setup_cfg):
        return TestCommand(argv=("python", "-m", "pytest"), source="setup.cfg: [tool:pytest]")

    package_json = project / "package.json"
    if package_json.is_file() and _package_json_has_test_script(package_json):
        return TestCommand(argv=("npm", "test"), source="package.json: scripts.test")

    return None
