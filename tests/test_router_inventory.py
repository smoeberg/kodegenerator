"""Every router module is mounted, or listed here with the reason it is not.

An endpoint module that exists but is not mounted can be exposed by a later
refactoring without anyone reviewing it. A new module must therefore be
imported and mounted in ``api/main.py`` or added to ``UNMOUNTED`` with a
reason in the same change.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNMOUNTED: dict[str, str] = {}


def _mounted() -> set[str]:
    tree = ast.parse((ROOT / "api" / "main.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "api.endpoints":
            names |= {alias.name for alias in node.names}
    return names


def test_every_endpoint_module_is_mounted_or_explained() -> None:
    modules = {
        p.stem
        for p in (ROOT / "api" / "endpoints").glob("*.py")
        if p.stem != "__init__"
    }
    unexplained = modules - _mounted() - set(UNMOUNTED)
    assert not unexplained, (
        f"router modules neither mounted nor explained: {sorted(unexplained)}"
    )
    assert set(UNMOUNTED) <= modules, "UNMOUNTED names a module that no longer exists"
    assert all(reason.strip() for reason in UNMOUNTED.values())
