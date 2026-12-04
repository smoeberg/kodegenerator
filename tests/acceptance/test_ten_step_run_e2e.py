"""The ten-step end-to-end test, carried out with a run id (D1).

AEI gap-matrix afsnit 8's ten steps, each proven against the real
production path — the real milestone runner, package line, worker
adapter, control councils, agent log store and read-models — with
scripted (deterministic) model calls and scripted coding agents, the
same acceptance pattern the governing plan prescribes. One run, ten
numbered proofs, one run id threading through all of them.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from execution.command_feed import command_feed
from execution.factory_events import FanoutSink, FileSink
from execution.milestone import FileMilestoneStore, MilestoneRunner
from execution.package_control import PackageControl, PackageLine
from execution.role_dialogue import fingerprint
from execution.run_timeline import run_timeline
from execution.task_compiler import compile_work_plan
from execution.worker_adapter import AgentRun, WorkerAdapter
from services.agent_log_store import FileAgentLogStore
from services.bot_llm_runtime import bound_model
from services.factory_workspace import FactoryWorkspaceManager
from services.forgejo_pr_status import fetch_pull_request_status
from services.test_discovery import TestCommand
from services.test_runner import run_tests
from tests.execution.test_contract_council import ScriptedProvider, contracts
from tests.execution.test_milestone import (
    APPROVE,
    FOUNDATION,
    METRICS,
    READY,
    REQUIREMENTS,
    RULES,
    DispatchCoder,
    commit,
    foundation_sprint,
    git,
    run_sprint,
    start,
)

TestCommand.__test__ = False  # a frozen spec, not a collectable test class

EXECUTION_ID = "wf-1"


@pytest.fixture(autouse=True)
def _checks_without_sandbox(monkeypatch, request):
    """Same convention as tests/execution: the factory's checks run without
    Bubblewrap here — the sandbox itself is tested on its own in
    test_check_sandbox.py with the integration runner (platform-skip env-01)."""
    if request.node.get_closest_marker("check_sandbox") is None:
        monkeypatch.setenv("DOR_CHECK_SANDBOX", "off")


DELIVERIES = {
    "contract-foundation": [FOUNDATION],
    "module-rules": [RULES],
    "module-metrics": [METRICS],
}


class RecordingCoder:
    """DispatchCoder plus a memory of where the agent actually ran.

    It also attaches the resources the real tool runners measure around
    the child process (GAP-38): the scripted agent is given a plausible
    cpu/rss footprint so the pass-through to the run id is proven end to
    end.
    """

    def __init__(self, inner: DispatchCoder) -> None:
        self.inner = inner
        self.runs: list[dict[str, Any]] = []

    def __call__(self, command: Any, prompt: str, cwd: Path, **kwargs: Any) -> AgentRun:
        # Observed while the workspace still exists: afterwards it is gone.
        gitdir = subprocess.run(
            ["git", "rev-parse", "--git-dir"], cwd=cwd, text=True, capture_output=True
        ).stdout.strip()
        self.runs.append({"cwd": cwd, "git_dir": gitdir})
        run = self.inner(command, prompt, cwd, **kwargs)
        return replace(
            run,
            resources={"cpu_seconds": 0.42, "max_rss_kb": 51200},
        )


class CaptureSink(FileSink):
    """The run log, kept in memory next to the file copy for assertions."""

    def __init__(self, root: Path, organization_id: str) -> None:
        super().__init__(root, organization_id)
        self.events: list[dict[str, Any]] = []

    def write(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        super().write(event)


@pytest.fixture
def plan():
    return compile_work_plan(
        contracts(),
        workflow_id=EXECUTION_ID,
        organization_id="org-1",
        contract_fingerprint=fingerprint(contracts()),
        architecture_fingerprint="a" * 64,
        requirements_fingerprint=REQUIREMENTS,
    )


@pytest.fixture
def factory(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.test")
    commit(
        root,
        {
            "README.md": "base\n",
            "tests/test_base.py": "def test_base():\n    assert True\n",
            # The project's own test marker: the worker gate must discover
            # and run the package's tests in the worktree (trin 6).
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
        },
        "base",
    )

    def build():
        coder = RecordingCoder(DispatchCoder(dict(DELIVERIES)))
        capture = CaptureSink(tmp_path / "run-logs", "org-1")
        logs = FileAgentLogStore(tmp_path / "logs", "org-1")
        workspaces = FactoryWorkspaceManager(root)

        # The worker gate runs the workspace's own tests (trin 6). The command
        # is pinned to the interpreter that runs this suite (the real
        # run_tests machinery, real pytest, in the worktree); discovery's
        # argv itself is unit-tested in services/test_discovery.
        def gate_tests(root_path: Path) -> dict[str, Any] | None:
            outcome = run_tests(
                root_path,
                command=TestCommand(
                    (sys.executable, "-m", "pytest", "-q", "tests"),
                    "pytest.ini",
                ),
            )
            return outcome.as_dict() if outcome else None

        adapter = WorkerAdapter(
            workspaces, logs, runner=coder, test_runner=gate_tests
        )
        control = PackageControl(
            workspaces,
            bound_model(
                ScriptedProvider("google", [APPROVE] * 40),
                brand="google",
                bot_profile_id="auditor",
            ),
            bound_model(
                ScriptedProvider("openai", [APPROVE] * 40),
                brand="google",
                bot_profile_id="controller",
            ),
            security=bound_model(
                ScriptedProvider("google", [APPROVE] * 40),
                brand="google",
                bot_profile_id="security",
            ),
            house_rules=[],
        )
        providers = {
            "system_architect": ScriptedProvider("google", [APPROVE] * 2),
            "product_owner": ScriptedProvider("google", [APPROVE] * 2),
            "release_manager": ScriptedProvider("google", [READY] * 2),
        }
        board = {
            role: bound_model(provider, brand="google", bot_profile_id=role)
            for role, provider in providers.items()
        }

        def suite(path: Path, ignore: Any = ()) -> dict[str, Any]:
            return {
                "status": "passed",
                "exit_code": 0,
                "command": ["python", "-m", "pytest"],
                "output": "all passed",
                "sandbox": "bubblewrap-process",
            }

        runner = MilestoneRunner(
            workspaces,
            PackageLine(adapter, control, workspaces),
            control,
            FileMilestoneStore(tmp_path / "milestones", "org-1"),
            whole_controller=bound_model(
                ScriptedProvider("openai", [APPROVE] * 4),
                brand="openai",
                bot_profile_id="whole",
            ),
            max_parallel=2,
            governance=board,
            events=FanoutSink(capture),
            suite_runner=suite,
        )
        runner.governance_providers = providers
        return root, runner, capture, coder, logs

    return build


def _forgejo_transport(pr_head_sha: str):
    """A deterministic Forgejo: one open PR for the delivered head, checks green."""
    calls: list[str] = []

    def transport(method: str, url: str, token: str | None) -> tuple[int, Any]:
        calls.append(url)
        if url.endswith("/pulls/7"):
            return 200, {
                "number": 7,
                "state": "open",
                "merged": False,
                "title": "module-rules: REG-01, REG-02",
                "head": {"sha": pr_head_sha},
                "html_url": "http://forgejo.test/org/repo/pulls/7",
            }
        if "/commits/" in url and url.endswith("/status"):
            return 200, {
                "statuses": [
                    {"context": "ci/tests", "status": "success", "target_url": ""}
                ]
            }
        raise AssertionError(f"unexpected forgejo call: {url}")

    transport.calls = calls  # type: ignore[attr-defined]
    return transport


def test_the_ten_step_run_carried_out_with_a_run_id(factory, plan) -> None:
    root, runner, capture, coder, logs = factory()
    main_before = git(root, "rev-parse", "main")

    # --- Trin 1: orkestratoren modtager opgaven --------------------------
    start(runner, plan)
    state = runner._store.get("M1")
    assert state["status"] == "running"
    assert state["work_plan_fingerprint"] == plan["fingerprint"]

    # Sprints: foundation (1) og modulerne (2), hver med menneskelig review.
    foundation_sprint(runner, plan)
    runner.start_sprint("M1", 2, actor="pm")
    final = run_sprint(runner, plan, 2)
    assert {
        name: pkg["status"] for name, pkg in final["packages"].items()
    } == {
        "contract-foundation": "merged",
        "module-rules": "merged",
        "module-metrics": "merged",
    }, str(
        {
            name: (pkg["status"], str(pkg.get("reason"))[:200])
            for name, pkg in final["packages"].items()
        }
    )
    runner.review_sprint("M1", 2, "approved", reviewer="pm")

    events = capture.events
    timeline = run_timeline(events, "M1")
    attempts = {
        a["package"]: a
        for a in timeline["attempts"]
        if a["attempt"] == 1
    }
    rules = attempts["module-rules"]

    # --- Trin 2: isoleret workspace --------------------------------------
    assert coder.runs, "the agent ran somewhere"
    for run in coder.runs:
        assert run["cwd"] != root, "the agent never works in the shared checkout"
        assert "worktrees" in run["git_dir"]
    assert git(root, "worktree", "list").count("\n") == 0

    # --- Trin 3: fetch + branch ------------------------------------------
    assert git(root, "rev-parse", "--verify", "milestone/M1")
    assert rules["branch"] and rules["head_sha"]
    # Parallel deliveries may be rebased at integration; the sprint record
    # carries the sha that actually landed on the milestone branch.
    merged = final["sprints"][-1]["packages"]["module-rules"]["merged_sha"]
    assert git(root, "merge-base", "--is-ancestor", merged, "milestone/M1") == ""

    # --- Trin 4: l\u00e6se kode og dokumentation (context packet) ------------
    log = logs.get(rules["log_reference"])
    assert log["context_packet"]["work_package"]["logical_task_id"] == "module-rules"
    assert log["prompt"] and log["prompt_fingerprint"]
    assert "src/rules" in log["prompt"]  # the packet names the write scope

    # --- Trin 5: afgr\u00e6nset kode\u00e6ndring --------------------------------
    assert log["diff"] and "def create" in log["diff"]
    assert set(log["status"] for _ in [0]) == {"delivered"}

    # --- Trin 6: k\u00f8re testpakken -----------------------------------------
    assert rules["tests"]["status"] == "passed"
    assert rules["tests"]["argv"] or rules["tests"].get("source")

    # --- Trin 7: resultater og logs med k\u00f8rsels-ID ------------------------
    assert rules["log_reference"].startswith("sha256:")
    assert rules["resources"]["execution_id"] == EXECUTION_ID
    assert rules["resources"]["cpu_seconds"] >= 0.0
    assert rules["resources"]["disk_bytes"] > 0

    # --- Trin 8: commit + PR (Forgejo l\u00e6ses tilbage) ---------------------
    assert git(root, "log", "-1", "--format=%an", merged) == "DOR worker adapter"
    # The bot's PR points at its delivered commit; DOR reads the state back.
    forgejo = _forgejo_transport(rules["head_sha"])
    pr = fetch_pull_request_status(
        "http://forgejo.test", "org", "repo", 7, transport=forgejo
    )
    assert pr.head_sha == rules["head_sha"] and pr.state == "open"
    assert pr.all_checks_passed()

    # --- Trin 9: forl\u00f8bet er l\u00e6sbart i GUI-read-modellerne ---------------
    feed = command_feed(events)
    assert {row["kind"] for row in feed} == {"agent", "test", "suite"}
    assert any(row["status"] == "passed" for row in feed)
    assert any(row["package"] == "module-rules" for row in feed)

    # --- Trin 10: kontrolbot + menneskelig merge --------------------------
    assert {e["data"]["decision"] for e in events if e["kind"] == "decision"} == {
        "passed"
    }
    controls = [
        e
        for e in events
        if e["kind"] == "control_stage"
        and (e.get("data") or {}).get("stage") in ("level1", "security", "level2")
    ]
    assert controls, "the control bots ran on the delivery"
    assert {e["data"]["stage"] for e in controls} == {
        "level1",
        "security",
        "level2",
    }
    assert git(root, "rev-parse", "main") == main_before  # only a human merges

    # --- K\u00f8rsels-ID'et g\u00e5r igen i hver leveret r\u00e6kke ---------------------
    delivered_rows = [a for a in timeline["attempts"] if a["status"] == "delivered"]
    assert len(delivered_rows) == 3
    for row in delivered_rows:
        assert row["resources"]["execution_id"] == EXECUTION_ID
        assert row["log_reference"].startswith("sha256:")
