"""Conflict registration and the rebase strategy (D3, GAP-15).

A rebase of the milestone branch onto a moved ``main`` can fail closed.
Until now that surfaced only as the string ``rebase onto main <sha>
conflicts`` — the project manager knew a conflict existed, not what
collided or what to do about it. The conflict is now registered while
the worktree still holds it (the conflicted paths), the affected
packages are derived from the deliveries' write scopes, and the report
carries the rebase strategy: rebuild the affected deliveries against
the new base, keep the rest.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=path, text=True, capture_output=True, check=False
    )
    return result.stdout.strip()


def collect_rebase_conflict(
    path: Path, *, onto_sha: str, top_sha: str
) -> dict[str, Any]:
    """Read the conflicted paths from a worktree whose rebase just failed.

    Called before the rebase is aborted: afterwards the worktree is clean
    and the information is gone.
    """
    files = sorted(
        line
        for line in _git(path, "diff", "--name-only", "--diff-filter=U").splitlines()
        if line.strip()
    )
    return {
        "kind": "rebase",
        "onto_sha": onto_sha,
        "top_sha": top_sha,
        "files": files,
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }


def _in_scope(file: str, allowed_paths: list[str]) -> bool:
    for allowed in allowed_paths:
        if file == allowed or file.startswith(allowed.rstrip("/") + "/"):
            return True
    return False


def _packages_with_scopes(state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The milestone's packages with their write scopes resolved.

    The live ``state["packages"]`` entries carry the run status but not
    always the write scope; the full package definitions live in
    ``state["work_plan_packages"]``. The scopes are resolved from the
    plan where the run state does not hold them.
    """
    packages: dict[str, dict[str, Any]] = {}
    for key, value in (state.get("packages") or {}).items():
        packages[str(key)] = dict(value)
    planned = state.get("work_plan_packages") or {}
    if not isinstance(planned, Mapping):
        planned = {str(p.get("logical_task_id")): p for p in planned}
    for task_id, definition in planned.items():
        entry = packages.setdefault(str(task_id), {})
        if not (entry.get("write_scope") or {}).get("allowed_paths"):
            entry["write_scope"] = definition.get("write_scope") or {}
    return packages


def affected_packages(
    conflict: Mapping[str, Any], state: Mapping[str, Any]
) -> list[str]:
    """The packages whose write scope covers a conflicted path."""
    files = list(conflict.get("files") or ())
    if not files:
        return []
    affected = []
    for task_id, package in _packages_with_scopes(state).items():
        scope = list((package.get("write_scope") or {}).get("allowed_paths") or ())
        if any(_in_scope(file, scope) for file in files):
            affected.append(task_id)
    return sorted(affected)


def remediation(
    conflict: Mapping[str, Any], affected: Sequence[str]
) -> dict[str, Any]:
    """The rebase strategy: rebuild the affected deliveries on the new base.

    The conflicted deliveries were bound to the old base; rather than
    hand-merging them, the orchestrator re-runs them with the new ``main``
    as their base — the same fail-closed rebuild the line already does for
    rework, now with an explicit new base. Packages outside the conflict
    keep their merged state.
    """
    return {
        "strategy": "rebuild_on_new_base",
        "packages": list(affected),
        "new_base": conflict.get("onto_sha"),
        "unaffected_action": "keep",
        "human_action": (
            "resolve on main first if the conflicting change is right"
            if affected
            else "resolve on main first; no delivery is affected"
        ),
    }


def build_report(
    conflict: Mapping[str, Any], state: Mapping[str, Any]
) -> dict[str, Any]:
    """The full report to the orchestrator: conflict, packages, strategy."""
    affected = affected_packages(conflict, state)
    return {
        **conflict,
        "affected_packages": affected,
        "remediation": remediation(conflict, affected),
    }
