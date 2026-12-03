"""Persistent per-bot git workspaces that survive between runs (D1, GAP-01/06).

A bot keeps one workspace per ``(bot_id, project_id)`` under a stable root
(``var/bot-workspaces/<bot_id>/<project_id>``). ``ensure`` reuses the
existing worktree (fetch, hard-reset to the exact base ref, clean) or
creates it from the base ref on a per-bot branch. ``release`` removes it.

Fail-closed rules:

* the workspace path must either not exist or be a git worktree of this
  repository — anything else is refused, never overwritten;
* identifiers are restricted to ``[A-Za-z0-9._-]`` (leading alphanumeric)
  so the stable path can never escape the workspace root;
* the base ref is resolved to an exact SHA before any reset, so a bot can
  never reset to a moving target.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO_ROOT / "var" / "bot-workspaces"

_SHA = re.compile(r"^[a-f0-9]{40}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class BotWorkspaceError(RuntimeError):
    """Raised when a bot workspace cannot be safely ensured or released."""


def _validate_id(kind: str, value: str) -> str:
    if not _ID.match(value):
        raise BotWorkspaceError(
            f"invalid {kind} identifier {value!r}: "
            "allowed are [A-Za-z0-9._-] with a leading alphanumeric"
        )
    return value


def _run_git(cmd: list[str], cwd: Path) -> str:
    result = subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise BotWorkspaceError(
            f"git command failed: {' '.join(cmd)}\nstderr: {result.stderr.strip()}"
        )
    return result.stdout


class BotWorkspaceManager:
    """Owns the stable per-bot workspace root for one repository."""

    def __init__(self, repo_root: Path | str, root: Path | str | None = None) -> None:
        self.repo_root = Path(repo_root).resolve()
        if not (self.repo_root / ".git").exists():
            raise BotWorkspaceError(f"not a valid git repository: {self.repo_root}")
        self.root = Path(root).resolve() if root else DEFAULT_ROOT

    def _workspace_path(self, bot_id: str, project_id: str) -> Path:
        return self.root / _validate_id("bot", bot_id) / _validate_id("project", project_id)

    def _branch_name(self, bot_id: str, project_id: str) -> str:
        return f"bot/{bot_id}/{project_id}"

    def _is_our_worktree(self, path: Path) -> bool:
        git_file = path / ".git"
        if not git_file.exists():
            return False
        listing = _run_git(["git", "worktree", "list", "--porcelain"], cwd=self.repo_root)
        resolved = str(path)
        for block in listing.split("\n\n"):
            fields = dict(
                line.split(" ", 1) for line in block.splitlines() if " " in line
            )
            if fields.get("worktree") == resolved:
                return True
        return False

    def ensure(
        self, bot_id: str, project_id: str, base_ref: str
    ) -> Path:
        """Return the workspace path, creating or resetting it to ``base_ref``."""
        path = self._workspace_path(bot_id, project_id)
        branch = self._branch_name(bot_id, project_id)

        if path.exists():
            if not self._is_our_worktree(path):
                raise BotWorkspaceError(
                    f"refusing to touch {path}: it exists but is not a worktree "
                    "of this repository (fail-closed)"
                )
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _run_git(
                ["git", "worktree", "add", "-B", branch, str(path), base_ref],
                cwd=self.repo_root,
            )

        resolved_base = _run_git(
            ["git", "rev-parse", f"{base_ref}^{{commit}}"], cwd=self.repo_root
        ).strip()
        if not _SHA.match(resolved_base):
            raise BotWorkspaceError(f"base ref {base_ref!r} did not resolve to a SHA")

        _run_git(["git", "fetch", "--all", "--prune"], cwd=path)
        _run_git(["git", "reset", "--hard", resolved_base], cwd=path)
        _run_git(["git", "clean", "-fdx"], cwd=path)
        return path

    def release(self, bot_id: str, project_id: str) -> None:
        """Remove the persistent workspace (idempotent)."""
        path = self._workspace_path(bot_id, project_id)
        if not path.exists():
            return
        if not self._is_our_worktree(path):
            raise BotWorkspaceError(
                f"refusing to remove {path}: it is not a registered worktree "
                "of this repository (fail-closed)"
            )
        _run_git(["git", "worktree", "remove", "--force", str(path)], cwd=self.repo_root)
        _run_git(["git", "worktree", "prune"], cwd=self.repo_root)
