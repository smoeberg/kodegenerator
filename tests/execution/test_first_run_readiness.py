"""The readiness gate proves the worker host before the first run starts.

Real stub binaries stand in for ``claude`` and ``codex``: they answer
``--version`` and ``--help`` with a fixed text, so the gate's checks of
``AGENT_COMMANDS``' exact flags and subcommand are exercised without any
model call.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from execution.first_run import CONFIG_PATH, load_config
from execution.readiness import readiness_report
from execution.worker_adapter import AGENT_COMMANDS

CLAUDE_FLAGS = (
    "--output-format",
    "--verbose",
    "--permission-mode",
    "--disallowedTools",
    "--model",
)
CLAUDE_HELP = " ".join(
    ["claude -p {prompt}", *CLAUDE_FLAGS, "run claude headless"]
)
CODEX_HELP = "codex exec {prompt} --json --sandbox workspace-write --model"
CODEX_SUBCOMMAND = "exec"


def _stub(bin_dir: Path, name: str, version: str, help_text: str) -> None:
    """A fake CLI: prints the version and the help text, nothing else."""
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / name
    script.write_text(
        f"#!/bin/sh\necho '{version}'\necho '{help_text}'\n", encoding="utf-8"
    )
    script.chmod(0o755)


def _install_stubs(bin_dir: Path, *, codex_help: str = CODEX_HELP) -> None:
    _stub(bin_dir, "claude", "claude 1.0.90", CLAUDE_HELP)
    _stub(bin_dir, "codex", "codex 0.55.0", codex_help)


def _report(**kwargs: Any) -> dict[str, Any]:
    """The real factory config; stubs are found through PATH by the caller."""
    config = load_config(CONFIG_PATH)
    return readiness_report(config, AGENT_COMMANDS, **kwargs)


def _ready(bin_dir: Path, monkeypatch: Any) -> None:
    _install_stubs(bin_dir)
    monkeypatch.setenv("PATH", str(bin_dir))


def test_a_ready_worker_passes_every_probe(tmp_path: Path, monkeypatch: Any) -> None:
    _ready(tmp_path, monkeypatch)
    report = _report(selftest=lambda: {"ok": True, "detail": "sandbox ok"})
    assert report["ok"], report["problems"]
    assert report["problems"] == []
    clis = report["sections"]["clis"]
    assert clis["ok"]
    assert "claude 1.0.90" in clis["detail"]
    assert "codex 0.55.0" in clis["detail"]
    assert report["sections"]["sandbox"]["ok"]
    assert report["sections"]["house_rules"]["ok"]


def test_an_unknown_flag_never_satisfies_the_contract(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _ready(
        tmp_path,
        monkeypatch,
    )
    # A CLI that only documents --sandbox-mode does not accept --sandbox.
    bin_dir = tmp_path
    script = bin_dir / "codex"
    script.write_text(
        "#!/bin/sh\necho 'codex 0.55.0'\necho 'codex exec --json --sandbox-mode x'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    report = _report(selftest=lambda: {"ok": True, "detail": "sandbox ok"})
    assert not report["ok"]
    assert any(
        "codex" in problem and "--sandbox" in problem for problem in report["problems"]
    ), report["problems"]


def test_a_missing_agent_binary_blocks_the_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Only claude is installed.
    _stub(tmp_path, "claude", "claude 1.0.90", CLAUDE_HELP)
    monkeypatch.setenv("PATH", str(tmp_path))
    report = _report(selftest=lambda: {"ok": True, "detail": "sandbox ok"})
    assert not report["ok"]
    assert any("codex" in problem for problem in report["problems"])


def test_a_failing_sandbox_selftest_blocks_the_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _ready(tmp_path, monkeypatch)
    report = _report(
        selftest=lambda: {"ok": False, "detail": "Bubblewrap failed to start"}
    )
    assert not report["ok"]
    assert any("sandbox" in problem for problem in report["problems"])
    assert report["sections"]["sandbox"] == {
        "ok": False,
        "detail": "Bubblewrap failed to start",
    }


def test_a_bad_role_assignment_blocks_the_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    _ready(tmp_path, monkeypatch)
    config = load_config(CONFIG_PATH)
    config = copy.deepcopy(config)
    # The code auditor must judge the coder from another producer.
    config["agents"]["code_auditor"] = {"brand": "openai"}
    report = readiness_report(
        config, AGENT_COMMANDS, selftest=lambda: {"ok": True, "detail": "sandbox ok"}
    )
    assert not report["ok"]
    assert any("code_auditor" in problem for problem in report["problems"])


def test_the_probes_can_be_skipped_without_failing_the_gate(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Nothing on PATH and no selftest: with the probes off, that is not a problem.
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    report = _report(probe_clis=False, probe_sandbox=False)
    assert report["ok"], report["problems"]
    assert "clis" not in report["sections"]
    assert "sandbox" not in report["sections"]
    assert report["sections"]["roles"]["ok"]
    assert report["sections"]["house_rules"]["ok"]
