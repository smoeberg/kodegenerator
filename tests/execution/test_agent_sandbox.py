"""Security tests for the coding-agent process boundary."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from execution.agent_sandbox import (
    AgentSandboxUnavailable,
    _sandbox_command,
    run_agent_isolated,
)


def test_agent_root_mounts_only_worktree_home_and_explicit_git_metadata(tmp_path):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    home = tmp_path / "agent-home"
    home.mkdir()
    metadata = tmp_path / "repo.git"
    metadata.mkdir()

    command = _sandbox_command(
        sys.executable,
        (sys.executable, "-c", "pass"),
        workspace,
        home,
        (metadata,),
    )

    assert "--tmpfs" in command and command[command.index("--tmpfs") + 1] == "/"
    assert "--unshare-pid" in command
    assert "--unshare-net" not in command  # outbound model API access is required
    assert [str(workspace), str(workspace)] == command[
        command.index("--bind", command.index(str(metadata)) + 1) + 1:
        command.index("--bind", command.index(str(metadata)) + 1) + 3
    ]
    assert "/run/secrets" not in command
    assert "/run" in command  # empty mount point only; host /run is never bound
    assert str(metadata) in command
    assert str(home) in command


def test_agent_sandbox_fails_closed_without_bubblewrap(tmp_path, monkeypatch):
    import execution.agent_sandbox as sandbox

    original = shutil.which

    def no_bwrap(name, path=None):
        if name == "bwrap":
            return None
        return original(name, path=path)

    monkeypatch.setattr(sandbox.shutil, "which", no_bwrap)
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: 1000)
    with pytest.raises(AgentSandboxUnavailable, match="bubblewrap"):
        sandbox.run_agent_isolated(
            (sys.executable, "-c", "pass"),
            tmp_path,
            {"PATH": os.environ.get("PATH", "")},
            10,
        )


@pytest.mark.skipif(
    shutil.which("bwrap") is None or os.geteuid() == 0,
    reason="requires unprivileged Bubblewrap user namespaces",
)
def test_real_agent_sandbox_cannot_see_host_secrets_or_write_outside_worktree(
    tmp_path,
):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    host_secret = tmp_path / "host-secret.txt"
    host_secret.write_text("do-not-expose")
    command = (
        sys.executable,
        "-c",
        (
            "from pathlib import Path; "
            "assert not Path('/run/secrets/postgres_password').exists(); "
            f"assert not Path({str(host_secret)!r}).exists(); "
            "Path('agent-was-here').write_text('ok')"
        ),
    )
    result = run_agent_isolated(
        command,
        workspace,
        {"PATH": os.environ.get("PATH", "")},
        30,
    )
    assert result["exit_code"] == 0, result["stderr"]
    assert (workspace / "agent-was-here").read_text() == "ok"
    assert host_secret.read_text() == "do-not-expose"
