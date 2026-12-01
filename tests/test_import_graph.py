"""Static check that every first-party import resolves to a real module.

The runtime cluster that was deleted in this change could not be found by
running the suite alone: the modules imported each other, so any entry point
was dead without being unreachable. This test makes the graph itself the
criterion, so a future dangling import fails here instead of at import time in
production.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Packages that are deliberately not importable from the default sys.path.
# phase5 is sys.path-injected legacy; see phase5/README.md.
EXCLUDED_TOP_LEVEL = {"phase5"}

# Directory names that shadow a third-party distribution rather than being one
# of our packages: ./alembic/ holds the migrations, not the alembic package.
SHADOWED_NAMES = {"alembic", "htmlcov", "build", "dist"}

# Imports guarded by ``if TYPE_CHECKING:`` never execute, so a dangling name
# there cannot break the application. They are still tracked, because an
# annotation that cannot be resolved is a latent bug for anything that calls
# get_type_hints(). This list may only shrink.
KNOWN_DEFERRED = {"domain.ast_policy"}

SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    "htmlcov",
    ".pytest_cache",
}


def _first_party_packages(root: Path) -> set[str]:
    """Top-level names that belong to this repository.

    Some of our packages (``services``) rely on implicit namespace packages and
    have no ``__init__.py``, so a plain package check would miss them.
    """
    packages = set()
    for child in root.iterdir():
        if not child.is_dir() or child.name in SKIP_DIRS | SHADOWED_NAMES:
            continue
        if child.name.startswith("."):
            continue
        if (child / "__init__.py").is_file() or any(child.glob("*.py")):
            packages.add(child.name)
    return packages


def _python_files(root: Path) -> list[Path]:
    files = []
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return sorted(files)


def _resolve(module: str) -> bool:
    relative = Path(*module.split("."))
    base = REPO_ROOT / relative
    if base.with_suffix(".py").is_file():
        return True
    # A directory is enough: implicit namespace packages such as ``services``
    # have no ``__init__.py``.
    return base.is_dir()


def _type_checking_nodes(tree: ast.AST) -> set[int]:
    """Ids of nodes that live inside an ``if TYPE_CHECKING:`` block."""
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            test = node.test
            name = getattr(test, "id", None) or getattr(test, "attr", None)
            if name in {"TYPE_CHECKING", "TYPE_CHECKING_"}:
                for child in node.body:
                    guarded.update(id(inner) for inner in ast.walk(child))
    return guarded


def _internal_imports(tree: ast.AST, packages: set[str]) -> tuple[set[str], set[str]]:
    guarded = _type_checking_nodes(tree)
    live: set[str] = set()
    deferred: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                continue
            (deferred if id(node) in guarded else live).add(node.module)
        elif isinstance(node, ast.Import):
            target = deferred if id(node) in guarded else live
            target.update(alias.name for alias in node.names)

    first_party = packages - EXCLUDED_TOP_LEVEL
    return (
        {m for m in live if m.split(".")[0] in first_party},
        {m for m in deferred if m.split(".")[0] in first_party},
    )


def test_every_first_party_import_resolves() -> None:
    packages = _first_party_packages(REPO_ROOT)
    assert {"runtime", "services", "domain", "api"} <= packages, (
        f"first-party package detection failed; found {sorted(packages)}"
    )

    unresolved: list[str] = []
    undecided: set[str] = set()
    for path in _python_files(REPO_ROOT):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        live, deferred = _internal_imports(tree, packages)
        for module in sorted(live):
            if not _resolve(module):
                unresolved.append(f"{path.relative_to(REPO_ROOT)}: {module}")
        for module in sorted(deferred):
            if not _resolve(module) and module not in KNOWN_DEFERRED:
                undecided.add(module)

    assert not unresolved, "unresolvable first-party imports:\n" + "\n".join(unresolved)
    assert not undecided, (
        "new TYPE_CHECKING-only imports of missing modules (add to KNOWN_DEFERRED "
        "only if the name is genuinely optional): " + ", ".join(sorted(undecided))
    )
