"""Filesystem isolation for untrusted coding-agent processes.

The agent receives only its worktree, a disposable HOME, the runtime needed
for its CLI, and explicitly selected read-only Git metadata. In particular,
the worker's /run/secrets, /app, /home and service mounts are not exposed.
Network access remains enabled because the agent must contact its model API;
this is not an egress-filtering boundary.
"""
from __future__ import annotations

import os
import shutil
import signal
import sys
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


class AgentSandboxUnavailable(RuntimeError):
    """The required Bubblewrap isolation cannot be provided."""


def _add_parent_directories(command: list[str], path: Path, known: set[str]) -> None:
    parents: list[Path] = []
    current = path.parent
    while current != Path("/") and str(current) not in known:
        parents.append(current)
        current = current.parent
    for directory in reversed(parents):
        command.extend(("--dir", str(directory)))
        known.add(str(directory))


def _limit_process() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3600, 3600))
    resource.setrlimit(resource.RLIMIT_AS, (4 * 1024**3, 4 * 1024**3))
    resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _sandbox_command(
    executable: str,
    argv: Sequence[str],
    workspace: Path,
    home: Path,
    read_only_paths: Sequence[Path],
    runtime_roots: Sequence[Path] = (),
) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise AgentSandboxUnavailable("bubblewrap (bwrap) is required for agent isolation")

    command = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-ipc",
        "--tmpfs", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",  # nosec B108 - private tmpfs inside the isolated root
    ]
    known = {"/", "/dev", "/proc", "/tmp"}  # nosec B108 - private sandbox mount
    for system_path in ("/usr", "/lib", "/lib64", "/bin"):
        if os.path.exists(system_path):
            command.extend(("--ro-bind", system_path, system_path))
            known.add(system_path)
    for root in runtime_roots:
        resolved = root.resolve(strict=True)
        if resolved == Path("/") or not resolved.is_dir():
            raise AgentSandboxUnavailable("agent runtime roots must be existing directories")
        if any(blocked == resolved or blocked in resolved.parents for blocked in (
            Path("/app"), Path("/etc"), Path("/home"), Path("/root")
        )):
            raise AgentSandboxUnavailable("agent runtime root exposes a blocked host path")
        if any(resolved == Path(system) or Path(system) in resolved.parents for system in (
            "/usr", "/lib", "/lib64", "/bin"
        )):
            continue
        _add_parent_directories(command, resolved, known)
        if str(resolved) not in known:
            command.extend(("--dir", str(resolved)))
            known.add(str(resolved))
        command.extend(("--ro-bind", str(resolved), str(resolved)))

    # Minimal network configuration and TLS trust; do not bind the host's
    # /etc tree, which may contain machine-specific credentials/configuration.
    for directory in ("/etc", "/etc/ssl", "/etc/ssl/certs"):
        command.extend(("--dir", directory))
        known.add(directory)
    for config_path in (
        "/etc/resolv.conf",
        "/etc/hosts",
        "/etc/nsswitch.conf",
        "/etc/passwd",
        "/etc/group",
        "/etc/os-release",
        "/etc/ssl/certs/ca-certificates.crt",
    ):
        if os.path.isfile(config_path):
            command.extend(("--ro-bind", config_path, config_path))

    # Explicit empty mount points make it clear that host service and secret
    # trees are not inherited into the sandbox.
    for directory in ("/app", "/home", "/root", "/run", "/var", "/srv"):
        command.extend(("--dir", directory))
        known.add(directory)

    mounts: list[tuple[Path, str]] = []
    for path in read_only_paths:
        resolved = path.resolve(strict=True)
        if resolved == workspace or workspace in resolved.parents:
            continue  # already visible through the worktree bind
        mounts.append((resolved, "ro"))
    mounts.extend(((workspace, "rw"), (home, "rw")))

    for mount_path, _mode in mounts:
        _add_parent_directories(command, mount_path, known)
        if mount_path.is_dir() and str(mount_path) not in known:
            command.extend(("--dir", str(mount_path)))
            known.add(str(mount_path))
    for mount_path, mode in mounts:
        command.extend(
            ("--ro-bind" if mode == "ro" else "--bind", str(mount_path), str(mount_path))
        )

    # Fake CLIs used by unit tests can live outside /usr. Expose only the
    # executable itself, read-only, not its containing host directory.
    resolved_executable = Path(executable).resolve(strict=True)
    if not any(
        resolved_executable == Path(root) or Path(root) in resolved_executable.parents
        for root in ("/usr", "/lib", "/lib64", "/bin")
    ):
        _add_parent_directories(command, resolved_executable, known)
        command.extend(("--ro-bind", str(resolved_executable), str(resolved_executable)))

    command.extend(("--chdir", str(workspace), "--", *argv))
    return command


def _runtime_roots(executable: str) -> tuple[Path, ...]:
    """Return only interpreter prefixes that contain the selected executable."""
    given = Path(executable).resolve()
    roots: set[Path] = set()
    for prefix in {sys.prefix, sys.base_prefix}:
        root = Path(prefix).resolve()
        if (
            root != Path("/usr")
            and Path("/usr") not in root.parents
            and (given == root or root in given.parents)
            and root.is_dir()
        ):
            roots.add(root)
    return tuple(sorted(roots))


def run_agent_isolated(
    argv: Sequence[str],
    workspace: Path,
    environment: Mapping[str, str],
    timeout_seconds: int,
    *,
    read_only_paths: Sequence[Path] = (),
) -> dict[str, Any]:
    """Run an agent in a fresh root with only explicit project/runtime mounts."""
    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir() or workspace.is_symlink():
        raise AgentSandboxUnavailable("agent workspace must be an existing real directory")
    if os.geteuid() == 0:
        raise AgentSandboxUnavailable("coding agents must not run as root")

    executable = shutil.which(argv[0], path=environment.get("PATH"))
    if not executable:
        raise AgentSandboxUnavailable(f"agent executable not found: {argv[0]}")

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="dor-agent-home-") as home_value:
        home = Path(home_value).resolve(strict=True)
        env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": environment.get("LANG", "C.UTF-8"),
            "LC_ALL": environment.get("LC_ALL", "C.UTF-8"),
            "TZ": environment.get("TZ", "UTC"),
            "HOME": str(home),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/bin/false",
            "SSH_ASKPASS": "/bin/false",
            **{
                key: value
                for key, value in environment.items()
                if key.endswith("_API_KEY") or key == "GIT_CONFIG_COUNT"
                or key.startswith("GIT_CONFIG_KEY_") or key.startswith("GIT_CONFIG_VALUE_")
            },
        }
        command = _sandbox_command(
            executable,
            (executable, *argv[1:]),
            workspace,
            home,
            read_only_paths,
            _runtime_roots(executable),
        )
        with tempfile.TemporaryFile(mode="w+b") as stdout_file, tempfile.TemporaryFile(
            mode="w+b"
        ) as stderr_file:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=workspace,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_file,
                    stderr=stderr_file,
                    start_new_session=True,
                    preexec_fn=_limit_process,
                )
                try:
                    process.wait(timeout=timeout_seconds)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    timed_out = True
                else:
                    timed_out = False
            except OSError as exc:
                raise AgentSandboxUnavailable(f"could not start isolated agent: {exc}") from exc

            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read(8 * 1024 * 1024 + 1).decode("utf-8", "replace")
            stderr = stderr_file.read(2 * 1024 * 1024 + 1).decode("utf-8", "replace")
            if len(stdout.encode("utf-8")) > 8 * 1024 * 1024 or len(
                stderr.encode("utf-8")
            ) > 2 * 1024 * 1024:
                raise AgentSandboxUnavailable("agent output exceeded the configured limit")

    return {
        "exit_code": None if timed_out else process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "duration_seconds": time.monotonic() - started,
    }
