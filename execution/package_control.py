"""Completion plan step 7: control of a delivered work package.

A delivery from the coder (step 6) passes three controls, in order:

1. **Fact check** (system, no language model). References in the delivery
   must exist; every acceptance criterion of the package needs a test that
   names it; the write scope is checked again; the factory runs the tests
   itself, because a test counts only when the system has run it.
2. **Level 1, technical** (code auditor). Diff, house rules and the fact
   check's test results; findings must point at a changed file and an
   existing line.
3. **Level 2, requirements and architecture** (context controller). Diff,
   requirements, acceptance criteria and the module contract; runs only after
   level 1 passed and cannot overturn a technical failure. Every finding says
   whether its cause is the ``code`` or the ``input`` (contract, kravspec or
   assumption).

Both control roles come from a different producer than the coder and get a
fixed context packet: never the coder's conversation or explanation. If no
independent producer is available, the control waits; it never falls back
to the coder's producer (decision 36).

:class:`PackageLine` drives one package to an outcome with the fixed
sorting from "Tilbagerulning frem for fejlretning" (decision 7 and 35): a
local, understood failure goes back to the coder at most twice; then the
package is discarded and built again by a fresh agent; if that fails too, it
goes to the human. A cause in the input stops the line and goes to the
change process. Every decision and its reason is recorded with the
measurements the agent statistics need.
"""

from __future__ import annotations

import copy
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from domain.factory_work import WriteScope
from domain.handoff import HandoffContract, HandoffEvidence
from domain.prompt_registry import prompt
from domain.role_process import (
    RoleAssignment,
    RoleCatalog,
    RoleProcessError,
    default_catalog,
    validate_assignment,
)
from execution.factory_events import NullSink, finding_summary, job_summary, tail
from execution.role_dialogue import REVIEW_SCHEMA, call_role, fingerprint
from execution.task_compiler import CONTRACT_ROOT
from execution.worker_adapter import (
    AGENT_COMMANDS,
    CODER_ROLE,
    HOUSE_RULES_VERSION,
    WorkerAdapter,
    WorkerResult,
    active_house_rules,
)
from services.bot_llm_runtime import BoundModel
from services.factory_workspace import FactoryWorkspaceError, FactoryWorkspaceManager

CODE_AUDITOR_ROLE = "code_auditor"
SECURITY_REVIEWER_ROLE = "security_reviewer"
TEST_DESIGNER_ROLE = "test_designer"
CONTEXT_CONTROLLER_ROLE = "context_controller"
CONTROL_FORMAT_VERSION = "dor-control-v1"
MAX_REWORK_ROUNDS = 2
OUTPUT_LIMIT = 8_000

#: An acceptance-criterion id as it appears in code, test names and docs
#: (``AC-REG-01-1`` or ``ac_reg_01_1``).
CRITERION_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])AC[-_][A-Z]+[-_]\d+[-_]\d+(?!\d)", re.IGNORECASE
)
_TEST_NAME = re.compile(r"(^test_|_test\.|\.test\.|\.spec\.|^conftest\.py$)")
#: The factory's own secret scan (deterministic; the security reviewer sees its result).
SECRET_PATTERNS = (
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("api_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']"
        ),
    ),
)
DEPENDENCY_FILES = re.compile(
    r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|poetry\.lock|Pipfile(\.lock)?|setup\.(py|cfg)"
    r"|package(-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|go\.(mod|sum)|Cargo\.(toml|lock)"
    r"|Gemfile(\.lock)?|composer\.(json|lock))$"
)
_ASSUMPTION_LINE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+\S")

LEVEL1_SCHEMA: dict[str, Any] = REVIEW_SCHEMA

LEVEL2_SCHEMA: dict[str, Any] = copy.deepcopy(REVIEW_SCHEMA)
_level2_item = LEVEL2_SCHEMA["properties"]["findings"]["items"]
_level2_item["properties"]["cause"] = {"type": "string", "enum": ["code", "input"]}
_level2_item["required"] = [*_level2_item["required"], "cause"]

LEVEL1_PROMPT = prompt("code_auditor", "audit_package")
LEVEL1_INSTRUCTIONS = LEVEL1_PROMPT.text

LEVEL2_PROMPT = prompt("context_controller", "check_package")
SECURITY_PROMPT = prompt("security_reviewer", "audit_package")
SECURITY_INSTRUCTIONS = SECURITY_PROMPT.text
LEVEL2_INSTRUCTIONS = LEVEL2_PROMPT.text


class PackageControlError(RuntimeError):
    """The control cannot produce a trustworthy result."""


def _truncate(text: str) -> str:
    return text if len(text) <= OUTPUT_LIMIT else "...\n" + text[-OUTPUT_LIMIT:]


def criterion_ref(text: str) -> str:
    return text.upper().replace("_", "-")


def is_test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    return bool(_TEST_NAME.search(pure.name)) or bool(
        {"tests", "test", "__tests__"} & set(pure.parts[:-1])
    )


# --------------------------------------------------------------------- #
# The factory's own test runs
# --------------------------------------------------------------------- #
@dataclass(frozen=True)
class CheckRequest:
    """What the factory runs on a checked-out delivery."""

    task_type: str
    test_files: tuple[str, ...]
    source_files: tuple[str, ...]


CheckRunner = Callable[[Path, CheckRequest], list[dict[str, Any]]]


def _check_environment(home: str) -> dict[str, str]:
    """No credentials reach code the factory did not write."""
    env = {
        name: os.environ[name]
        for name in ("PATH", "LANG", "LC_ALL", "TZ")
        if name in os.environ
    }
    env.update(HOME=home, PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0")
    return env


def _run(name: str, command: list[str], cwd: Path, timeout: int) -> dict[str, Any]:
    """Delivered code is untrusted: it runs in the check sandbox (fails closed)."""
    from execution.check_sandbox import run_isolated

    return run_isolated(name, command, cwd, timeout)


def run_python_checks(
    path: Path, request: CheckRequest, *, timeout: int = 900
) -> list[dict[str, Any]]:
    """Run the delivery's Python tests (and ruff, when installed) in ``path``.

    The contract foundation writes contract tests that must fail until the
    modules exist, so for it the tests only have to be collectable.
    """
    python_tests = [f for f in request.test_files if f.endswith(".py")]
    results: list[dict[str, Any]] = []
    if not python_tests:
        results.append(
            {
                "name": "tests",
                "status": "not_available",
                "command": [],
                "exit_code": None,
                "output": "no Python test files to run",
            }
        )
    else:
        collect = request.task_type == "contract_foundation"
        results.append(
            _run(
                "tests",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    *(["--collect-only"] if collect else []),
                    *python_tests,
                ],
                path,
                timeout,
            )
        )
    sources = [f for f in request.source_files if f.endswith(".py")]
    ruff = _which("ruff")
    if sources and ruff:
        results.append(
            _run("lint", [ruff, "check", "--no-cache", *sources], path, timeout)
        )
    else:
        results.append(
            {
                "name": "lint",
                "status": "not_available",
                "command": [],
                "exit_code": None,
                "output": "no Python sources"
                if not sources
                else "ruff is not installed",
            }
        )
    return results


def _which(name: str) -> str | None:
    from shutil import which

    return which(name)


# --------------------------------------------------------------------- #
# Fact check
# --------------------------------------------------------------------- #
def fact_check(
    workspaces: FactoryWorkspaceManager,
    delivery: WorkerResult,
    package: Mapping[str, Any],
    contracts: Mapping[str, Any],
    *,
    base_sha: str,
    runner: CheckRunner = run_python_checks,
) -> dict[str, Any]:
    """The deterministic control of a delivery. No language model."""
    head = str(delivery.head_sha)
    findings: list[dict[str, Any]] = []

    def finding(code: str, target: str, issue: str) -> None:
        findings.append(
            {
                "id": f"FC-{len(findings) + 1}",
                "code": code,
                "target": target,
                "issue": issue,
            }
        )

    scope = WriteScope(
        tuple(package["write_scope"]["allowed_paths"]),
        tuple(package["write_scope"].get("denied_paths") or ()),
    )
    try:
        affected = workspaces.changed_paths(base_sha, head, scope)
    except FactoryWorkspaceError as exc:
        affected = workspaces.changed_paths(base_sha, head)
        # GAP-50: a protected path is its own finding, not a scope matter -
        # no write scope could have allowed it.
        code = (
            "destruction_protection"
            if "protected path" in str(exc)
            else "out_of_scope"
        )
        finding(code, "write_scope", str(exc))

    known = {str(c["id"]).upper() for c in contracts.get("acceptance_criteria") or []}
    criteria = {str(c).upper() for c in package.get("criterion_ids") or []}
    contents = {
        p: text for p in affected if (text := workspaces.read_file(head, p)) is not None
    }
    tested: dict[str, set[str]] = {}
    invented = 0
    for path, text in contents.items():
        for number, line in enumerate(text.splitlines(), 1):
            for match in CRITERION_PATTERN.finditer(line):
                ref = criterion_ref(match.group(0))
                if ref not in known:
                    invented += 1
                    finding(
                        "invented_reference",
                        f"{path}:{number}",
                        f"{ref} (written {match.group(0)!r}) is not an acceptance criterion of the project",
                    )
                elif is_test_path(path):
                    tested.setdefault(ref, set()).add(path)

    # Contract tests from the foundation for this module's criteria count too.
    contract_tests: list[str] = []
    if package.get("task_type") != "contract_foundation":
        for path in workspaces.list_files(head, CONTRACT_ROOT):
            if not is_test_path(path):
                continue
            text = workspaces.read_file(head, path) or ""
            refs = {criterion_ref(m.group(0)) for m in CRITERION_PATTERN.finditer(text)}
            if refs & criteria:
                contract_tests.append(path)
                for ref in refs & criteria:
                    tested.setdefault(ref, set()).add(path)

    if package.get("task_type") != "contract_foundation":
        # Decision 43: a module's criteria are judged by the test designer's
        # acceptance tests in contracts/, not only by the coder's own tests.
        accepted = {
            ref for ref, paths in tested.items() if set(paths) & set(contract_tests)
        }
        for criterion in sorted(criteria - accepted):
            finding(
                "criterion_without_acceptance_test",
                criterion,
                f"no acceptance test from the contract foundation names {criterion}",
            )

    secrets = []
    for path, text in contents.items():
        for number, line in enumerate(text.splitlines(), 1):
            for kind, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    secrets.append({"path": path, "line": number, "kind": kind})
                    finding(
                        "secret_in_delivery",
                        f"{path}:{number}",
                        f"the factory's secret scan found a {kind.replace('_', ' ')}",
                    )
                    break  # one finding per line

    for criterion in sorted(criteria - set(tested)):
        finding(
            "criterion_without_test",
            criterion,
            f"no test in the delivery names {criterion}",
        )

    test_files = tuple(
        sorted({*(p for p in contents if is_test_path(p)), *contract_tests})
    )
    source_files = tuple(sorted(p for p in contents if not is_test_path(p)))
    if not test_files:
        finding("no_tests", "delivery", "the delivery contains no tests")
        checks: list[dict[str, Any]] = []
    else:
        with workspaces.checkout(head) as path:
            checks = runner(
                path,
                CheckRequest(str(package.get("task_type")), test_files, source_files),
            )
        for check in checks:
            if check["status"] == "failed":
                finding(
                    f"{check['name']}_failed",
                    check["name"],
                    f"the factory's own {check['name']} run failed (exit {check['exit_code']})",
                )
        tests_passed = any(
            c["name"] == "tests" and c["status"] == "passed" for c in checks
        )
        if not tests_passed and not any(f["code"] == "tests_failed" for f in findings):
            finding(
                "tests_not_run",
                "tests",
                "the factory could not run the delivery's tests; a test counts only when the system ran it",
            )

    assumptions = sum(
        1
        for path, text in contents.items()
        if PurePosixPath(path).name == "ASSUMPTIONS.md"
        for line in text.splitlines()
        if _ASSUMPTION_LINE.match(line)
    )
    return {
        "findings": findings,
        "checks": checks,
        "affected_paths": list(affected),
        "test_files": list(test_files),
        "criteria_tested": {k: sorted(v) for k, v in sorted(tested.items())},
        "secret_scan": {"patterns": [k for k, _ in SECRET_PATTERNS], "hits": secrets},
        "dependency_changes": sorted(p for p in affected if DEPENDENCY_FILES.search(p)),
        "measurements": {
            "invented_references": invented,
            "out_of_scope_changes": sum(
                1 for f in findings if f["code"] == "out_of_scope"
            ),
            "assumptions": assumptions,
            "secrets_found": len(secrets),
        },
    }


# --------------------------------------------------------------------- #
# Reviewer fact check (rule 5: findings point at a file and line)
# --------------------------------------------------------------------- #
def verify_findings(
    review: Mapping[str, Any],
    *,
    files: Mapping[str, str],
    other_targets: set[str],
    requirement_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    verified, rejected = [], []
    for item in review.get("findings") or []:
        target = str(item.get("target") or "")
        problems = []
        path, _, line = target.rpartition(":") if ":" in target else (target, "", "")
        if target in other_targets:
            pass
        elif path in files and line.isdigit():
            if not 1 <= int(line) <= max(1, len(files[path].splitlines())):
                problems.append(f"line {line} does not exist in {path}")
        elif target in files:
            pass
        else:
            problems.append(f"unknown target {target!r}")
        unknown = [
            r for r in item.get("requirement_ids") or [] if r not in requirement_ids
        ]
        if unknown:
            problems.append(f"unknown requirements {unknown}")
        entry = dict(item)
        if problems:
            entry["rejected_because"] = problems
            rejected.append(entry)
        else:
            verified.append(entry)
    return verified, rejected


# --------------------------------------------------------------------- #
# The control of one delivery
# --------------------------------------------------------------------- #
class PackageControl:
    """Fact check, level 1 and level 2 on one delivery (completion plan step 7)."""

    def __init__(
        self,
        workspaces: FactoryWorkspaceManager,
        auditor: BoundModel,
        controller: BoundModel,
        *,
        security: BoundModel | None = None,
        catalog: RoleCatalog | None = None,
        runner: CheckRunner = run_python_checks,
        house_rules: list[dict[str, str]] | None = None,
        project_rules: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._workspaces = workspaces
        self._auditor = auditor
        self._controller = controller
        self._security = security
        self._catalog = catalog or default_catalog()
        self._runner = runner
        self._house_rules = house_rules
        self._project_rules = [dict(r) for r in project_rules]

    def independence_problem(
        self,
        package_id: str,
        delivered_role: str,
        brand: str,
        session: str,
        run_key: str,
        *,
        test_designer: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Why the controls cannot run now, or ``None``."""
        if self._security is None:
            return "no security reviewer is configured; a delivery is not controlled without one"
        delivered = RoleAssignment(
            delivered_role, package_id, delivered_role, brand, session
        )
        assignments = [
            RoleAssignment(
                role, package_id, role, model.identity.brand, f"{run_key}:{role}"
            )
            for role, model in (
                (CODE_AUDITOR_ROLE, self._auditor),
                (SECURITY_REVIEWER_ROLE, self._security),
                (CONTEXT_CONTROLLER_ROLE, self._controller),
            )
        ]
        if test_designer is not None and delivered_role == CODER_ROLE:
            # The acceptance tests the coder is judged by come from another producer.
            assignments.append(
                RoleAssignment(
                    TEST_DESIGNER_ROLE,
                    package_id,
                    TEST_DESIGNER_ROLE,
                    str(test_designer["brand"]),
                    str(test_designer["session_id"]),
                )
            )
        try:
            for assignment in assignments:
                validate_assignment(self._catalog, assignment, [delivered])
        except RoleProcessError as exc:
            return str(exc)
        return None

    def check(
        self,
        delivery: WorkerResult,
        package: Mapping[str, Any],
        contracts: Mapping[str, Any],
        kravspec: Mapping[str, Any],
        *,
        base_sha: str,
        organization_id: str,
        actor_id: str,
        run_key: str,
        architecture: Mapping[str, Any] | None = None,
        test_designer: Mapping[str, Any] | None = None,
        events: Any = None,
    ) -> dict[str, Any]:
        if delivery.status != "delivered" or not delivery.head_sha:
            raise PackageControlError("only a delivered package can be controlled")
        events = events or NullSink()
        package_id = str(package["logical_task_id"])
        coder_job = delivery.agent_job
        waiting = self.independence_problem(
            package_id,
            str(coder_job.get("role") or CODER_ROLE),
            str(coder_job["agent"]["brand"]),
            str(coder_job["session_id"]),
            run_key,
            test_designer=test_designer,
        )
        if waiting:
            return {
                "status": "waiting",
                "stage": "independence",
                "reason": waiting,
                "findings": [],
                "agent_jobs": [],
            }

        result: dict[str, Any] = {
            "control_format": CONTROL_FORMAT_VERSION,
            "head_sha": delivery.head_sha,
            "agent_jobs": [],
            "level1": None,
            "security": None,
            "level2": None,
        }
        facts = fact_check(
            self._workspaces,
            delivery,
            package,
            contracts,
            base_sha=base_sha,
            runner=self._runner,
        )
        result["fact_check"] = facts
        events.emit(
            "control_stage",
            f"Faktakontrol: {'bestået' if not facts['findings'] else str(len(facts['findings'])) + ' fund'}",
            level="info" if not facts["findings"] else "warning",
            stage="fact_check",
            status="passed" if not facts["findings"] else "failed",
            findings=finding_summary(facts["findings"]),
            checks=_checks_summary(facts.get("checks")),
            criteria_tested=facts.get("criteria_tested"),
            secret_scan=facts.get("secret_scan"),
        )
        if facts["findings"]:
            return {
                **result,
                "status": "failed",
                "stage": "fact_check",
                "cause": "code",
                "findings": [
                    {
                        **f,
                        "severity": "blocking",
                        "requirement_ids": [],
                        "source": "fact_check",
                    }
                    for f in facts["findings"]
                ],
            }

        head = str(delivery.head_sha)
        files = {
            p: text
            for p in facts["affected_paths"]
            if (text := self._workspaces.read_file(head, p)) is not None
        }
        diff = self._workspaces.diff(base_sha, head)
        requirement_ids = {str(r) for r in package.get("requirement_ids") or []}
        all_requirement_ids = {
            str(r.get("id")) for r in kravspec.get("requirements") or []
        }
        test_results = {
            "checks": facts["checks"],
            "criteria_tested": facts["criteria_tested"],
        }
        work_package = {
            "logical_task_id": package_id,
            "task_type": package.get("task_type"),
            "module_id": package.get("module_id"),
            "requirement_ids": sorted(requirement_ids),
            "criterion_ids": list(package.get("criterion_ids") or []),
        }

        level1 = self._review(
            result,
            CODE_AUDITOR_ROLE,
            self._auditor,
            LEVEL1_INSTRUCTIONS,
            LEVEL1_SCHEMA,
            {
                "control_format": CONTROL_FORMAT_VERSION,
                "work_package": work_package,
                "diff": diff,
                "house_rules": {
                    "version": HOUSE_RULES_VERSION,
                    "active": self._house_rules
                    if self._house_rules is not None
                    else active_house_rules(),
                },
                "project_rules": self._project_rules,
                "factory_test_results": test_results,
            },
            files=files,
            other_targets=set(),
            requirement_ids=all_requirement_ids,
            organization_id=organization_id,
            actor_id=actor_id,
            run_key=run_key,
        )
        _emit_review(
            events, "level1", CODE_AUDITOR_ROLE, level1, result["agent_jobs"][-1:]
        )
        if level1["open_findings"]:
            return {
                **result,
                "status": "failed",
                "stage": "level1",
                "cause": "code",
                "findings": [{**f, "cause": "code"} for f in level1["open_findings"]],
            }

        security = self._review(
            result,
            SECURITY_REVIEWER_ROLE,
            self._security,
            SECURITY_INSTRUCTIONS,
            LEVEL1_SCHEMA,
            {
                "control_format": CONTROL_FORMAT_VERSION,
                "work_package": work_package,
                "diff": diff,
                "dependency_changes": facts["dependency_changes"],
                "secret_scan": facts["secret_scan"],
                "house_rules": {
                    "version": HOUSE_RULES_VERSION,
                    "active": self._house_rules
                    if self._house_rules is not None
                    else active_house_rules(),
                },
                "factory_test_results": test_results,
            },
            files=files,
            other_targets=set(),
            requirement_ids=all_requirement_ids,
            organization_id=organization_id,
            actor_id=actor_id,
            run_key=run_key,
        )
        _emit_review(
            events,
            "security",
            SECURITY_REVIEWER_ROLE,
            security,
            result["agent_jobs"][-1:],
        )
        if security["open_findings"]:
            return {
                **result,
                "status": "failed",
                "stage": "security",
                "cause": "code",
                "findings": [{**f, "cause": "code"} for f in security["open_findings"]],
            }

        criteria = {str(c["id"]): c for c in contracts.get("acceptance_criteria") or []}
        module_id = package.get("module_id")
        level2 = self._review(
            result,
            CONTEXT_CONTROLLER_ROLE,
            self._controller,
            LEVEL2_INSTRUCTIONS,
            LEVEL2_SCHEMA,
            {
                "control_format": CONTROL_FORMAT_VERSION,
                "work_package": work_package,
                "diff": diff,
                "requirements": [
                    r
                    for r in kravspec.get("requirements") or []
                    if str(r.get("id")) in requirement_ids
                ],
                "acceptance_criteria": [
                    criteria[c] for c in work_package["criterion_ids"] if c in criteria
                ],
                "contracts": [
                    m
                    for m in contracts.get("modules") or []
                    if package.get("task_type") == "contract_foundation"
                    or m.get("module_id") == module_id
                ],
                "approved_architecture": dict(architecture or {}),
                "factory_test_results": test_results,
            },
            files=files,
            other_targets={*work_package["criterion_ids"], *requirement_ids},
            requirement_ids=all_requirement_ids,
            organization_id=organization_id,
            actor_id=actor_id,
            run_key=run_key,
        )
        _emit_review(
            events, "level2", CONTEXT_CONTROLLER_ROLE, level2, result["agent_jobs"][-1:]
        )
        if level2["open_findings"]:
            causes = {f.get("cause") for f in level2["open_findings"]}
            return {
                **result,
                "status": "failed",
                "stage": "level2",
                "cause": "input" if "input" in causes else "code",
                "findings": level2["open_findings"],
            }
        return {**result, "status": "passed", "stage": "level2", "findings": []}

    def _review(
        self,
        result: dict[str, Any],
        role: str,
        model: BoundModel,
        instructions: str,
        schema: Mapping[str, Any],
        packet: Mapping[str, Any],
        *,
        files: Mapping[str, str],
        other_targets: set[str],
        requirement_ids: set[str],
        organization_id: str,
        actor_id: str,
        run_key: str,
    ) -> dict[str, Any]:
        review, turn = call_role(
            model,
            purpose=f"package_control:{role}",
            role=role,
            round_number=1,
            instructions=instructions,
            schema=schema,
            context_packet=packet,
            organization_id=organization_id,
            actor_id=actor_id,
            run_key=run_key,
            prompt_version=_PROMPTS[role].ref,
        )
        result["agent_jobs"].append(turn.job())
        verified, rejected = verify_findings(
            review,
            files=files,
            other_targets=other_targets,
            requirement_ids=requirement_ids,
        )
        open_findings = [
            {**f, "source": role}
            for f in verified
            if f["severity"] in {"blocking", "major"}
        ]
        level = {
            "role": role,
            "verdict": review.get("verdict"),
            "packet_fingerprint": fingerprint(packet),
            "findings": verified,
            "rejected_findings": rejected,
            "open_findings": open_findings,
            # A "revise" verdict without a verifiable finding is recorded, not obeyed.
            "unsupported_verdict": review.get("verdict") == "revise"
            and not open_findings,
            "passed": not open_findings,
        }
        result[_LEVELS[role]] = level
        return level


_PROMPTS = {
    CODE_AUDITOR_ROLE: LEVEL1_PROMPT,
    SECURITY_REVIEWER_ROLE: SECURITY_PROMPT,
    CONTEXT_CONTROLLER_ROLE: LEVEL2_PROMPT,
}
_LEVELS = {
    CODE_AUDITOR_ROLE: "level1",
    SECURITY_REVIEWER_ROLE: "security",
    CONTEXT_CONTROLLER_ROLE: "level2",
}


# --------------------------------------------------------------------- #
# Sorting: rework, discard and rebuild, change of input, human
# --------------------------------------------------------------------- #
def triage(
    control: Mapping[str, Any] | None,
    *,
    worker_failed: bool,
    generation: int,
    rework_rounds: int,
    max_rework: int = MAX_REWORK_ROUNDS,
) -> str:
    """The fixed sorting from "Tilbagerulning frem for fejlretning"."""
    if worker_failed:
        # Not understood: discard and build again with a fresh agent, once.
        return "regenerate" if generation == 1 else "escalate"
    assert control is not None
    if control["status"] == "passed":
        return "passed"
    if control["status"] == "waiting":
        return "waiting"
    if control.get("cause") == "input":
        return "change_input"
    if generation == 1 and rework_rounds < max_rework:
        return "rework"
    return "regenerate" if generation == 1 else "escalate"


@dataclass(frozen=True)
class AgentChoice:
    """A coding agent for one generation of a package."""

    agent: str
    api_key: str | None
    model: str | None = None


class PackageLine:
    """Drive one work package from coder to a controlled outcome."""

    def __init__(
        self,
        adapter: WorkerAdapter,
        control: PackageControl,
        workspaces: FactoryWorkspaceManager,
        *,
        max_rework: int = MAX_REWORK_ROUNDS,
    ) -> None:
        if max_rework < 0:
            raise ValueError("max_rework must be >= 0")
        self._adapter = adapter
        self._control = control
        self._workspaces = workspaces
        self._max_rework = max_rework

    def _test_designer_conflict(self, package, choice, test_designer) -> str | None:
        return _test_designer_conflict_check(
            self._control._catalog, package, choice, test_designer
        )

    def deliver(
        self,
        package: Mapping[str, Any],
        contracts: Mapping[str, Any],
        kravspec: Mapping[str, Any],
        *,
        coder: AgentChoice,
        base_sha: str,
        execution_id: str,
        organization_id: str,
        actor_id: str,
        fresh_coder: AgentChoice | None = None,
        architecture: Mapping[str, Any] | None = None,
        timeout_seconds: int = 3600,
        run_id: str = "",
        test_designer: Mapping[str, Any] | None = None,
        events: Any = None,
        workflow_id: str | None = None,
    ) -> dict[str, Any]:
        """``run_id`` names this run of the package (a sprint run, a rebuild): model
        calls are idempotent per run, so a new run must not reuse an old one's keys."""
        events = events or NullSink()
        task_id = str(package["logical_task_id"])
        attempts: list[dict[str, Any]] = []
        agent_jobs: list[dict[str, Any]] = []
        superseded: list[str] = []
        generation, rework_rounds, attempt = 1, 0, 0
        start_sha: str | None = None
        findings: list[dict[str, Any]] | None = None
        final: WorkerResult | None = None

        while True:
            attempt += 1
            choice = coder if generation == 1 else (fresh_coder or coder)
            conflict = self._test_designer_conflict(package, choice, test_designer)
            if conflict:
                # Checked before any code is written: a coder from the test
                # designer's producer would be judged by its own producer's tests.
                events.emit(
                    "waiting",
                    f"Venter: koderen {choice.agent} er ikke uafhængig af testdesigneren",
                    level="warning",
                    reason=conflict,
                )
                return {
                    "status": "waiting",
                    "work_package": task_id,
                    "branch": None,
                    "head_sha": None,
                    "base_sha": base_sha,
                    "delivery": None,
                    "reason": f"coder {choice.agent}: {conflict}",
                    "attempts": attempts,
                    "agent_jobs": agent_jobs,
                    "measurements": _measurements(attempts),
                }
            kind = (
                "initial" if attempt == 1 else ("rework" if start_sha else "regenerate")
            )
            events.emit(
                "coder_started",
                f"Forsøg {attempt} ({kind}): {choice.agent}"
                + (f" ({choice.model})" if choice.model else "")
                + (f" retter {len(findings)} fund" if findings else ""),
                attempt=attempt,
                generation=generation,
                attempt_kind=kind,
                agent=choice.agent,
                model=choice.model,
                rework_findings=finding_summary(findings),
            )
            result = self._adapter.run(
                package,
                contracts,
                kravspec,
                agent=choice.agent,
                base_sha=base_sha,
                execution_id=execution_id,
                api_key=choice.api_key,
                model=choice.model,
                timeout_seconds=timeout_seconds,
                attempt=attempt,
                start_sha=start_sha,
                rework_findings=findings,
                workflow_id=workflow_id,
            )
            agent_jobs.append(result.agent_job)
            job = job_summary(result.agent_job)
            events.emit(
                "coder_finished",
                f"Forsøg {attempt}: {result.status}"
                + (f" ({result.reason})" if result.reason else "")
                + (f", {job['seconds']} s" if job.get("seconds") is not None else "")
                + (
                    f", {len(result.affected_paths)} filer"
                    if result.affected_paths
                    else ""
                ),
                level="info" if result.status == "delivered" else "warning",
                attempt=attempt,
                status=result.status,
                reason=result.reason,
                branch=result.branch,
                head_sha=result.head_sha,
                affected_paths=list(result.affected_paths),
                log_reference=result.log_reference,
                job=job,
            )
            tests = result.agent_job.get("tests")
            if tests:
                # The board follows the test step as its own timeline entry
                # (GAP-35/37): what ran, how long it took, what it decided.
                tests_status = tests.get("status")
                events.emit(
                    "tests_finished",
                    f"Fors\u00f8g {attempt}: tests {tests_status}"
                    + (
                        f" ({tests.get('duration_seconds')} s)"
                        if tests.get("duration_seconds") is not None
                        else f" ({tests.get('reason')})"
                        if tests.get("reason")
                        else ""
                    ),
                    level="info"
                    if tests_status in ("passed", "not_run")
                    else "warning",
                    attempt=attempt,
                    status=tests_status,
                    argv=tests.get("argv") or [],
                    source=tests.get("source"),
                    exit_code=tests.get("exit_code"),
                    duration_seconds=tests.get("duration_seconds"),
                    reason=tests.get("reason"),
                    regression=tests.get("regression"),
                )
            if result.status == "delivered" and result.head_sha:
                # GAP-30: the handoff to the next role is an explicit, sealed
                # contract — the evidence it points at, never a narrative.
                handoff = HandoffContract(
                    handoff_id=f"{task_id}:a{attempt}",
                    from_role="coder",
                    to_role="controller",
                    package_id=task_id,
                    inputs=(HandoffEvidence("commit", base_sha),),
                    outputs=(
                        HandoffEvidence("commit", result.head_sha),
                        HandoffEvidence(
                            "agent_log",
                            result.log_reference,
                            result.status,
                        ),
                    ),
                )
                events.emit(
                    "handoff_sealed",
                    f"Forsøg {attempt}: handoff coder → controller forseglet"
                    f" ({handoff.fingerprint()[:12]})",
                    attempt=attempt,
                    handoff=handoff.as_dict(),
                )
            control = None
            if result.status == "delivered":
                control = self._control.check(
                    result,
                    package,
                    contracts,
                    kravspec,
                    base_sha=base_sha,
                    organization_id=organization_id,
                    actor_id=actor_id,
                    run_key=f"{execution_id}:{run_id or base_sha[:12]}:{task_id}:a{attempt}:control",
                    architecture=architecture,
                    test_designer=test_designer,
                    events=events,
                )
                agent_jobs.extend(control.get("agent_jobs") or [])
            decision = triage(
                control,
                worker_failed=result.status != "delivered",
                generation=generation,
                rework_rounds=rework_rounds,
                max_rework=self._max_rework,
            )
            attempts.append(
                {
                    "attempt": attempt,
                    "generation": generation,
                    "kind": kind,
                    "agent": choice.agent,
                    "worker": {
                        "status": result.status,
                        "reason": result.reason,
                        "branch": result.branch,
                        "head_sha": result.head_sha,
                        "log_reference": result.log_reference,
                    },
                    "control": _control_summary(control),
                    "decision": decision,
                    "reason": _reason(result, control, decision),
                }
            )
            events.emit(
                "decision",
                f"Forsøg {attempt}: {decision} — {attempts[-1]['reason']}",
                level="info" if decision == "passed" else "warning",
                attempt=attempt,
                decision=decision,
                reason=attempts[-1]["reason"],
                control=_control_summary(control),
            )
            if decision == "rework":
                rework_rounds += 1
                start_sha = result.head_sha
                findings = list(control["findings"]) if control else []
                superseded.append(str(result.branch))
                continue
            if decision == "regenerate":
                generation, rework_rounds, start_sha, findings = 2, 0, None, None
                if result.branch:
                    superseded.append(result.branch)
                continue
            final = result
            break

        keep = final.branch if decision in {"passed", "waiting"} else None
        for branch in {*superseded, *([final.branch] if final.branch else [])}:
            if branch and branch != keep:
                self._workspaces.discard_branch(branch)
        status = {"escalate": "escalated"}.get(decision, decision)
        return {
            "status": status,
            "work_package": task_id,
            "branch": keep,
            "head_sha": final.head_sha if keep else None,
            "base_sha": base_sha,
            # What a later recheck needs: the delivery that was kept.
            "delivery": {
                "affected_paths": list(final.affected_paths),
                "log_reference": final.log_reference,
                "coder_job": final.agent_job,
            }
            if keep
            else None,
            "reason": attempts[-1]["reason"],
            "attempts": attempts,
            "agent_jobs": agent_jobs,
            "measurements": _measurements(attempts),
        }


def _test_designer_conflict_check(
    catalog: RoleCatalog,
    package: Mapping[str, Any],
    choice: AgentChoice,
    test_designer: Mapping[str, Any] | None,
) -> str | None:
    if test_designer is None or package.get("task_type") == "contract_foundation":
        return None
    command = AGENT_COMMANDS.get(choice.agent)
    if command is None:
        return None
    package_id = str(package["logical_task_id"])
    try:
        validate_assignment(
            catalog,
            RoleAssignment(
                TEST_DESIGNER_ROLE,
                package_id,
                TEST_DESIGNER_ROLE,
                str(test_designer["brand"]),
                str(test_designer["session_id"]),
            ),
            [
                RoleAssignment(
                    CODER_ROLE, package_id, CODER_ROLE, command.brand, "planned"
                )
            ],
        )
    except RoleProcessError as exc:
        return str(exc)
    return None


def _control_summary(control: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if control is None:
        return None
    facts = control.get("fact_check") or {}
    return {
        "status": control["status"],
        "stage": control.get("stage"),
        "cause": control.get("cause"),
        "reason": control.get("reason"),
        "findings": list(control.get("findings") or []),
        "checks": [
            {k: c.get(k) for k in ("name", "status", "exit_code", "sandbox")}
            for c in facts.get("checks") or []
        ],
        "fact_check_measurements": dict(facts.get("measurements") or {}),
        "level1_passed": (control.get("level1") or {}).get("passed"),
        "security_passed": (control.get("security") or {}).get("passed"),
        "level2_passed": (control.get("level2") or {}).get("passed"),
        "rejected_reviewer_findings": sum(
            len((control.get(level) or {}).get("rejected_findings") or [])
            for level in ("level1", "security", "level2")
        ),
        "unsupported_verdicts": sum(
            1
            for level in ("level1", "security", "level2")
            if (control.get(level) or {}).get("unsupported_verdict")
        ),
    }


def _reason(
    result: WorkerResult, control: Mapping[str, Any] | None, decision: str
) -> str:
    if result.status != "delivered":
        return f"worker: {result.reason}"
    assert control is not None
    if control["status"] == "waiting":
        return f"control waits: {control.get('reason')}"
    if control["status"] == "passed":
        return "fact check, level 1 and level 2 passed"
    codes = sorted(
        {str(f.get("code") or f.get("id")) for f in control.get("findings") or []}
    )
    return f"{control.get('stage')} failed ({control.get('cause')}): {', '.join(codes)}"


def _measurements(attempts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    controls = [a["control"] for a in attempts if a["control"]]
    first = next((c for c in controls if c["status"] != "waiting"), None)

    def first_try(level: str) -> bool | None:
        """Did the first controlled delivery pass ``level``? Not reached is not passed."""
        if first is None:
            return None
        return bool(first[f"{level}_passed"])

    final = controls[-1] if controls else None
    return {
        "fact_check_passed_first_try": None
        if first is None
        else first["stage"] != "fact_check",
        "level1_passed_first_try": first_try("level1"),
        "security_passed_first_try": first_try("security"),
        "level2_passed_first_try": first_try("level2"),
        "secrets_found": sum(
            c["fact_check_measurements"].get("secrets_found", 0) for c in controls
        ),
        "invented_references": sum(
            c["fact_check_measurements"].get("invented_references", 0) for c in controls
        ),
        "out_of_scope_changes": sum(
            1
            for a in attempts
            if str(a["worker"]["reason"] or "").startswith("write scope violated")
        )
        + sum(
            c["fact_check_measurements"].get("out_of_scope_changes", 0)
            for c in controls
        ),
        "rework_rounds": sum(1 for a in attempts if a["decision"] == "rework"),
        "discarded_attempts": sum(1 for a in attempts if a["decision"] == "regenerate"),
        "assumptions": (final or {})
        .get("fact_check_measurements", {})
        .get("assumptions", 0)
        if final and final["status"] == "passed"
        else None,
        "rejected_reviewer_findings": sum(
            c["rejected_reviewer_findings"] for c in controls
        ),
        "unsupported_verdicts": sum(c["unsupported_verdicts"] for c in controls),
    }


# --------------------------------------------------------------------- #
# Configuration from the Bot Catalog
# --------------------------------------------------------------------- #
class PackageControlConfigurationError(RuntimeError):
    pass


def default_package_control(
    organization_id: str, workspaces: FactoryWorkspaceManager
) -> PackageControl | None:
    """Build the controls from configured Bot Catalog profiles.

    ``DOR_CODE_AUDITOR_BOT_PROFILE``, ``DOR_SECURITY_REVIEWER_BOT_PROFILE`` and
    ``DOR_CONTEXT_CONTROLLER_BOT_PROFILE`` name the three control roles. None
    set: no controls configured (a delivery is then not controlled and cannot
    pass). Only some set: fail closed. Independence from the coder is checked per delivery.
    """
    from execution.factory_setup import profile_for

    auditor = profile_for(
        organization_id, "code_auditor", "DOR_CODE_AUDITOR_BOT_PROFILE"
    )
    controller = profile_for(
        organization_id, "context_controller", "DOR_CONTEXT_CONTROLLER_BOT_PROFILE"
    )
    security = profile_for(
        organization_id, "security_reviewer", "DOR_SECURITY_REVIEWER_BOT_PROFILE"
    )
    if not auditor and not controller and not security:
        return None
    if not auditor or not controller or not security:
        raise PackageControlConfigurationError(
            "DOR_CODE_AUDITOR_BOT_PROFILE, DOR_SECURITY_REVIEWER_BOT_PROFILE and "
            "DOR_CONTEXT_CONTROLLER_BOT_PROFILE must all be set for the package controls"
        )
    from api.dependencies import resolve_bot_model_for

    return PackageControl(
        workspaces,
        resolve_bot_model_for(organization_id, auditor),
        resolve_bot_model_for(organization_id, controller),
        security=resolve_bot_model_for(organization_id, security),
    )


def _checks_summary(checks: Any) -> Any:
    """The factory's own test run in a control: status, exit code, output tail."""
    if not isinstance(checks, Mapping):
        return checks
    return {
        k: (tail(v) if k in {"output", "stdout", "stderr"} else v)
        for k, v in checks.items()
    }


def _emit_review(
    events: Any,
    stage: str,
    role: str,
    review: Mapping[str, Any],
    jobs: list[Mapping[str, Any]],
) -> None:
    open_findings = review.get("open_findings") or []
    events.bind(role=role).emit(
        "control_stage",
        f"{stage}: "
        + (f"{len(open_findings)} åbne fund" if open_findings else "bestået")
        + (
            f", {len(review.get('rejected_findings') or [])} fund afvist (ikke efterprøvet)"
            if review.get("rejected_findings")
            else ""
        ),
        level="warning" if open_findings else "info",
        stage=stage,
        status="failed" if open_findings else "passed",
        findings=finding_summary(open_findings),
        rejected_findings=finding_summary(review.get("rejected_findings")),
        verdict=review.get("verdict"),
        unsupported_verdict=review.get("unsupported_verdict"),
        jobs=[job_summary(j) for j in jobs],
    )
