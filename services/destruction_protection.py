"""Destruction protection for bot deliveries (D3, GAP-50).

Git protects ``main`` (ruleset: required PR, no deletions, no
non-fast-forward) and the write scope keeps each delivery inside its
package. Neither can protect the factory itself: a write scope is
package configuration, and once the ruleset has allowed a merge, git
cannot see what the merge destroyed. This module is the hard policy
outside both: the runtime database, database files, secret material,
git internals, the factory's CI and gates, its critical files and the
governing plan documents can never be written or deleted by a bot
delivery — whatever a package's write scope claims.

The rules are not configurable and are not read from the environment:
a protection that a package (or an env var) could switch off would not
be a protection. A human merges every delivery; changing this policy is
a human code change on ``main`` like any other.
"""

from __future__ import annotations

from collections.abc import Iterable

#: The runtime database, file-backed: a bot must never touch it.
RUNTIME_DATABASES = ("dor_runtime.db",)

#: Any file with these suffixes is data or key material, not code.
DATABASE_SUFFIXES = (".db", ".sqlite", ".sqlite3")
SECRET_SUFFIXES = (".pem", ".key")

#: Environment and secret files (``.env``, ``.env.local``, ...).
ENV_FILES_PREFIX = ".env"

#: Git internals and the factory's CI and gates: destroying or weakening
#: them destroys the control system itself.
GIT_INTERNALS_PREFIX = ".git"
FACTORY_CI_PREFIXES = (".github/", "ci/")

#: Files the factory runs on; deleting or rewriting them is destruction.
CRITICAL_FILES = ("AGENTS.md", "requirements.lock", "SECURITY.md")

#: The governing plan documents: bots implement the plan, they do not
#: rewrite it.
PLAN_PREFIX = "docs/plan/"


def protection_reason(path: str) -> str | None:
    """Why ``path`` is protected, or ``None`` when it is not."""
    if path in RUNTIME_DATABASES:
        return "the runtime database"
    if path.endswith(DATABASE_SUFFIXES):
        return "a database file"
    if path.endswith(SECRET_SUFFIXES) or path == ENV_FILES_PREFIX or path.startswith(
        ENV_FILES_PREFIX + "."
    ):
        return "secret material"
    if path == GIT_INTERNALS_PREFIX or path.startswith(GIT_INTERNALS_PREFIX + "/"):
        return "git internals"
    if path.startswith(FACTORY_CI_PREFIXES):
        return "the factory's CI and gates"
    if path in CRITICAL_FILES:
        return "a critical factory file"
    if path.startswith(PLAN_PREFIX):
        return "the governing plan documents"
    return None


def violations(paths: Iterable[str]) -> tuple[str, ...]:
    """The protected paths among the changed paths, sorted."""
    return tuple(sorted(p for p in paths if protection_reason(p) is not None))


class DestructionProtectionError(RuntimeError):
    """A delivery tried to write or delete a protected path."""


def assert_no_protected_paths(paths: Iterable[str]) -> None:
    """Fail closed when a delivery touches a protected path."""
    hit = violations(paths)
    if hit:
        details = ", ".join(f"{path} ({protection_reason(path)})" for path in hit)
        raise DestructionProtectionError(
            f"delivery touches protected paths: {details}"
        )
