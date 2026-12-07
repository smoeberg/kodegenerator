"""The first run's readiness gate.

Before M1 starts, the worker host must prove that every part the run
depends on is actually present: the agent CLIs accept the exact arguments
``AGENT_COMMANDS`` uses, the sandbox holds (the worker's startup proof),
the role assignment allows the run, and the house-rule register is live.

Fail-closed: anything that cannot be verified is a problem, not a warning.
The gate never executes a model call - it only probes the local contract.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from typing import Any

from execution.first_run import assignment_report
from execution.worker_adapter import AgentCommand, active_house_rules

PROBE_TIMEOUT_SECONDS = 15
MAX_VERSION_CHARS = 120

#: ``--version`` and ``--help`` output can be anything; keep the report short.
Runner = Callable[[list[str]], str | None]
Lookup = Callable[[str], str | None]
Selftest = Callable[[], dict[str, Any]]


def _default_runner(argv: list[str]) -> str | None:
    """Combined stdout+stderr, or ``None`` when the probe cannot run."""
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (completed.stdout + completed.stderr).strip()


def _flags(argv: tuple[str, ...]) -> tuple[list[str], str | None]:
    """Flag tokens (``--...``) and the subcommand, if the CLI uses one.

    The subcommand is the first token after the binary that is neither a
    flag nor the ``{prompt}`` placeholder; scanning stops at the first
    flag so flag values such as ``stream-json`` are not mistaken for one.
    """
    flags = [token for token in argv if token.startswith("--")]
    subcommand: str | None = None
    for token in argv[1:]:
        if token.startswith("-") or token.startswith("{"):
            break
        subcommand = token
        break
    return flags, subcommand


def _mentioned(help_text: str, token: str) -> bool:
    """Whole-token match, so ``--sandbox-mode`` does not satisfy ``--sandbox``."""
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", help_text) is not None


def cli_readiness(
    commands: Mapping[str, AgentCommand],
    *,
    lookup: Lookup | None = None,
    runner: Runner | None = None,
) -> dict[str, dict[str, str]]:
    """Per tool: is the binary there, and does it accept our exact contract?"""
    lookup = lookup or (lambda binary: shutil.which(binary))
    runner = runner or _default_runner
    report: dict[str, dict[str, str]] = {}
    for tool, command in commands.items():
        binary = command.argv[0]
        found = lookup(binary)
        if not found:
            report[tool] = {
                "status": "missing",
                "detail": f"the {binary} binary is not on PATH",
            }
            continue
        version = runner([found, "--version"])
        if version is None:
            report[tool] = {
                "status": "incompatible",
                "detail": f"{binary} --version did not run",
            }
            continue
        flags, subcommand = _flags(command.argv)
        flags += [token for token in command.model_argv if token.startswith("--")]
        help_argv = [found, *([subcommand] if subcommand else []), "--help"]
        help_text = runner(help_argv)
        if help_text is None:
            report[tool] = {
                "status": "incompatible",
                "detail": f"{binary} --help did not run",
            }
            continue
        missing = [
            token for token in flags if not _mentioned(help_text, token)
        ]
        if subcommand and not _mentioned(help_text, subcommand):
            missing.insert(0, subcommand)
        if missing:
            report[tool] = {
                "status": "incompatible",
                "detail": f"{binary} does not document: {', '.join(missing)}",
            }
            continue
        report[tool] = {
            "status": "ok",
            "detail": version.splitlines()[0][:MAX_VERSION_CHARS],
        }
    return report


def _house_rules_readiness() -> dict[str, Any]:
    try:
        rules = active_house_rules()
    except OSError as exc:
        return {"ok": False, "detail": f"the house rules cannot be read: {exc}"}
    if not rules:
        return {
            "ok": False,
            "detail": "no active house rules - the run would have no rule register",
        }
    return {"ok": True, "detail": f"{len(rules)} active house rules"}


def _default_selftest() -> dict[str, Any]:
    from execution.factory_worker import sandbox_selftest

    return sandbox_selftest()


def readiness_report(
    config: Mapping[str, Any],
    commands: Mapping[str, AgentCommand],
    *,
    probe_clis: bool = True,
    probe_sandbox: bool = True,
    lookup: Lookup | None = None,
    runner: Runner | None = None,
    selftest: Selftest | None = None,
    catalog: Any = None,
) -> dict[str, Any]:
    """Every section verified, or the first run does not start."""
    sections: dict[str, Any] = {}
    problems: list[str] = []
    warnings: list[str] = []

    assignment = assignment_report(config, catalog)
    warnings.extend(assignment["warnings"])
    problems.extend(f"roles: {problem}" for problem in assignment["problems"])
    sections["roles"] = {
        "ok": not assignment["problems"],
        "detail": "the role assignment allows the first run"
        if not assignment["problems"]
        else "; ".join(assignment["problems"]),
    }

    if probe_clis:
        try:
            clis = cli_readiness(commands, lookup=lookup, runner=runner)
        except Exception as exc:  # noqa: BLE001 - fail-closed, reported
            clis = {}
            problems.append(f"clis: the probe failed: {type(exc).__name__}: {exc}")
        for tool, result in clis.items():
            if result["status"] != "ok":
                problems.append(f"clis: {tool}: {result['detail']}")
        sections["clis"] = {
            "ok": all(result["status"] == "ok" for result in clis.values()),
            "detail": "; ".join(
                f"{tool}: {result['detail']}" for tool, result in clis.items()
            ),
        }

    if probe_sandbox:
        try:
            sandbox = (selftest or _default_selftest)()
        except Exception as exc:  # noqa: BLE001 - fail-closed, reported
            sandbox = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        if not sandbox.get("ok"):
            problems.append(f"sandbox: {sandbox.get('detail', 'the selftest failed')}")
        sections["sandbox"] = {
            "ok": bool(sandbox.get("ok")),
            "detail": str(sandbox.get("detail", "")),
        }

    house_rules = _house_rules_readiness()
    if not house_rules["ok"]:
        problems.append(f"house rules: {house_rules['detail']}")
    sections["house_rules"] = house_rules

    return {
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "sections": sections,
    }
