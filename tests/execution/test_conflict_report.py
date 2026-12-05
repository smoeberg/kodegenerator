"""The conflict report and the rebase strategy (D3, GAP-15)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from execution.conflict_report import (
    affected_packages,
    build_report,
    collect_rebase_conflict,
    remediation,
)


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=path, text=True, capture_output=True, check=True
    ).stdout.strip()


def commit(path: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", ".")
    git(path, "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD")


def test_the_conflicted_paths_are_collected_while_the_worktree_holds_them(
    tmp_path,
) -> None:
    base = tmp_path / "repo"
    base.mkdir()
    git(base, "init", "-q", "-b", "main")
    git(base, "config", "user.name", "T")
    git(base, "config", "user.email", "t@t.test")
    commit(base, {"src/rules/store.py": "a = 1\n"}, "base")
    # The two sides must diverge: the milestone branch and a moved main.
    git(base, "checkout", "-qb", "milestone")
    top = commit(base, {"src/rules/store.py": "a = 2\n"}, "milestone side")
    git(base, "checkout", "-q", "main")
    onto = commit(base, {"src/rules/store.py": "a = 3\n"}, "main side")

    path, cleanup = worktree(base, top)
    try:
        rebased = subprocess.run(
            ["git", "rebase", onto], cwd=path, text=True, capture_output=True
        )
        assert rebased.returncode != 0
        conflict = collect_rebase_conflict(path, onto_sha=onto, top_sha=top)
        assert conflict["files"] == ["src/rules/store.py"]
        assert conflict["kind"] == "rebase"
        assert conflict["onto_sha"] == onto and conflict["top_sha"] == top
        assert conflict["collected_at"]
        subprocess.run(["git", "rebase", "--abort"], cwd=path, capture_output=True)
    finally:
        cleanup()


def worktree(base: Path, ref: str = "HEAD"):
    path = base.parent / "wt"
    git(base, "worktree", "add", "-q", str(path), ref)
    return (path, lambda: git(base, "worktree", "prune"))


def test_affected_packages_come_from_the_deliveries_write_scopes() -> None:
    conflict = {"files": ["contracts/rules.py", "README.md"]}
    state = {
        "packages": {
            "contract-foundation": {"write_scope": {"allowed_paths": ["contracts"]}},
            "module-rules": {
                "write_scope": {"allowed_paths": ["src/rules", "tests/rules"]}
            },
            "module-metrics": {"write_scope": {"allowed_paths": ["src/metrics"]}},
        }
    }
    assert affected_packages(conflict, state) == ["contract-foundation"]


def test_affected_packages_resolve_their_scopes_from_the_work_plan() -> None:
    # A live milestone state: the run entries carry no write scope, the
    # full definitions live in work_plan_packages.
    conflict = {"files": ["src/rules/store.py"]}
    state = {
        "packages": {"module-rules": {"status": "pending"}},
        "work_plan_packages": [
            {
                "logical_task_id": "module-rules",
                "write_scope": {"allowed_paths": ["src/rules"], "denied_paths": []},
            }
        ],
    }
    assert affected_packages(conflict, state) == ["module-rules"]


def test_the_remediation_strategy_rebuilds_on_the_new_base() -> None:
    conflict = {"kind": "rebase", "onto_sha": "abc123", "files": ["src/rules/store.py"]}
    plan = remediation(conflict, ["module-rules"])
    assert plan["strategy"] == "rebuild_on_new_base"
    assert plan["packages"] == ["module-rules"]
    assert plan["new_base"] == "abc123"
    assert plan["unaffected_action"] == "keep"
    # Nothing affected: the human still knows what to do.
    assert "no delivery is affected" in remediation(conflict, [])["human_action"]


def test_the_report_is_the_whole_story_for_the_orchestrator() -> None:
    conflict = {
        "kind": "rebase",
        "onto_sha": "abc123",
        "top_sha": "def456",
        "files": [],
        "collected_at": "2025-12-03T12:00:00+00:00",
    }
    state = {"packages": {}}
    report = build_report(conflict, state)
    assert report["affected_packages"] == []
    assert report["remediation"]["strategy"] == "rebuild_on_new_base"
    # The report carries the collection moment from the collector.
    assert report["collected_at"] == "2025-12-03T12:00:00+00:00"
