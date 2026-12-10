"""The first end-to-end run (completion plan step 8a), by hand.

``config/first_run/factory.yaml`` says which producer holds which role.
This command line checks that assignment against the role catalog, creates
the Bot Catalog entries through the DOR API (keys are read from the
operator's environment and stored encrypted; they are never printed), and
drives the milestone from the pipeline as DOR reports it at the contracts
gate, with every fingerprint recomputed: start, one sprint at a time,
finish, and a report of what ran automatically, what a human did and what
broke. Approval and merge stay with the project board
(``python -m execution.milestone approve`` / ``mark-merged``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from domain.role_process import RoleCatalog, RoleKind, default_catalog

CONFIG_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "first_run" / "factory.yaml"
)
#: Roles that judge the whole milestone and must be independent of every builder.
MILESTONE_JUDGES = (
    "context_controller",
    "system_architect",
    "product_owner",
    "release_manager",
    "code_auditor",
    "security_reviewer",
)
BUILDERS = ("test_designer", "coder")


class FirstRunError(RuntimeError):
    pass


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def role_brands(config: Mapping[str, Any]) -> dict[str, str]:
    connections = {c["connection_id"]: c for c in config["connections"]}
    deployments = {d["deployment_id"]: d for d in config["deployments"]}
    brands: dict[str, str] = {}
    for profile in config["profiles"]:
        deployment = deployments.get(profile["deployment_id"])
        if deployment is None:
            raise FirstRunError(
                f"{profile['bot_profile_id']}: unknown deployment {profile['deployment_id']}"
            )
        connection = connections.get(deployment["connection_id"])
        if connection is None:
            raise FirstRunError(
                f"{deployment['deployment_id']}: unknown connection {deployment['connection_id']}"
            )
        brands[profile["role"]] = connection["brand"]
    for role, agent in config["agents"].items():
        brands[role] = agent["brand"]
    return brands


#: Control relations that actually run in the first run: (controller, controlled).
#: Other catalog relations between assigned roles are reported as warnings.
EXERCISED = {
    ("architecture_reviewer", "architect"),
    ("context_controller", "contract_author"),
    ("system_architect", "task_producer"),
    *(
        (judge, builder)
        for judge in ("code_auditor", "security_reviewer", "context_controller")
        for builder in BUILDERS
    ),
    ("test_designer", "coder"),
}


def check_config(
    config: Mapping[str, Any], catalog: RoleCatalog | None = None
) -> list[str]:
    """Problems with the role assignment; empty means the first run can go."""
    return assignment_report(config, catalog)["problems"]


def assignment_report(
    config: Mapping[str, Any], catalog: RoleCatalog | None = None
) -> dict[str, list[str]]:
    """``problems`` block the run; ``warnings`` are catalog relations between
    roles on the same producer that the first run does not exercise."""
    catalog = catalog or default_catalog()
    problems: list[str] = []
    warnings: list[str] = []
    try:
        brands = role_brands(config)
    except FirstRunError as exc:
        return {"problems": [str(exc)], "warnings": []}
    for role in brands:
        if role not in catalog.roles:
            problems.append(f"{role} is not a role in the catalog")
        elif catalog.role(role).kind is not RoleKind.AGENT:
            problems.append(f"{role} is not an agent role")
    known = [r for r in brands if r in catalog.roles]
    for controller in known:
        for controlled in known:
            if (
                controller != controlled
                and catalog.controls(controller, controlled)
                and brands[controller] == brands[controlled]
            ):
                message = f"{controller} controls {controlled} but both are {brands[controller]}"
                if (controller, controlled) in EXERCISED:
                    problems.append(message)
                else:
                    warnings.append(message + " (not exercised in the first run)")
    for judge in MILESTONE_JUDGES:
        for builder in BUILDERS:
            if (
                judge in brands
                and builder in brands
                and brands[judge] == brands[builder]
            ):
                problems.append(
                    f"{judge} judges code built by {builder}, both {brands[judge]}"
                )
    if brands.get("test_designer") == brands.get("coder"):
        problems.append("the coder must not come from the test designer's producer")
    envs = [p["env"] for p in config["profiles"]]
    if len(envs) != len(set(envs)):
        problems.append("two profiles share an environment variable")
    if len(set(brands.values())) < 3:
        problems.append("the first run needs at least three producers")
    return {"problems": sorted(set(problems)), "warnings": sorted(set(warnings))}


# --------------------------------------------------------------------- #
# Bot Catalog setup through the DOR API
# --------------------------------------------------------------------- #
class Api:
    def __init__(self, base_url: str, token: str, organization_id: str) -> None:
        from services.llm_adapters import validate_http_url

        self._base = validate_http_url(base_url).rstrip("/")
        self._token = token
        self.organization_id = organization_id

    def call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        sep = "&" if "?" in path else "?"
        url = f"{self._base}{path}{sep}organization_id={self.organization_id}"
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310 - base URL validated as HTTP(S) in __init__.
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")


#: Fields compared when an entry already exists (desired key -> response key).
_COMPARE = {
    "connection": ("brand", "adapter_type", "endpoint", "region", "data_boundary"),
    "deployment": (
        "connection_id",
        "model_id",
        "model_family",
        "max_context_tokens",
        "max_output_tokens",
        "structured_output",
    ),
    "profile": ("deployment_id", "capabilities", "budget_policy"),
}


def _differences(
    kind: str, desired: Mapping[str, Any], existing: Mapping[str, Any]
) -> list[str]:
    out = []
    for key in _COMPARE[kind]:
        want, have = desired.get(key), existing.get(key)
        if key == "capabilities":
            want, have = sorted(want or []), sorted(have or [])
        if key == "budget_policy":
            want = {k: v for k, v in (want or {}).items()}
            have = {k: (have or {}).get(k) for k in want}
        if want != have:
            out.append(f"{key}: wants {want!r}, has {have!r}")
    return out


def setup(
    config: Mapping[str, Any],
    api: Api,
    environ: Mapping[str, str] = os.environ,
    *,
    rotate_keys: bool = False,
    keys: Mapping[str, str] | None = None,
) -> list[str]:
    """Reconcile the Bot Catalog with the configuration; returns a log.

    Every entry is looked up first. A missing entry is created; an existing
    one must match the configuration field by field, or setup stops and says
    what differs: a different entry is never silently reused, and setup never
    changes an existing one (that is a governed change). Keys already stored
    are kept unless ``rotate_keys``. Setup is safe to run again after a
    partial failure: it converges, it does not roll back.

    ``keys`` maps a connection id to a key typed in the web app; such a key is
    always stored (entering it is the decision to replace). Otherwise the key
    comes from the connection's ``key_env``. A connection needs a key only
    when DOR does not already hold one, and that is checked before anything
    is created.
    """
    from services.bot_provider_credentials import credential_reference

    log: list[str] = []
    gov = "/api/v1/bot-governance"
    cp = f"/api/v1/control-plane/organizations/{api.organization_id}/bot-provider-credentials"
    budget = config.get("budget") or {}
    typed = {k: v.strip() for k, v in (keys or {}).items() if str(v or "").strip()}

    def given(connection: Mapping[str, Any]) -> str:
        return (
            typed.get(connection["connection_id"])
            or environ.get(str(connection.get("key_env") or ""), "").strip()
        )

    def stored(connection_id: str) -> bool:
        status, body = api.call("GET", f"{cp}/{connection_id}")
        return status == 200 and bool((body or {}).get("credential_configured"))

    missing = [
        c
        for c in config["connections"]
        if not given(c) and not stored(c["connection_id"])
    ]
    if missing:
        raise FirstRunError(
            "no key for "
            + ", ".join(
                f"{c['connection_id']} (enter it, or set {c.get('key_env')})"
                for c in missing
            )
        )

    def existing(kind: str, key: str, value: str) -> Mapping[str, Any] | None:
        status, body = api.call("GET", f"{gov}/{kind}s")
        if status != 200:
            raise FirstRunError(f"cannot list {kind}s: HTTP {status}")
        matches = [e for e in body or [] if e.get(key) == value]
        return (
            max(matches, key=lambda e: e.get("version") or e.get("revision") or 0)
            if matches
            else None
        )

    def reconcile(kind: str, key: str, desired: dict[str, Any]) -> Mapping[str, Any]:
        current = existing(kind, key, desired[key])
        if current is not None:
            diff = _differences(kind, desired, current)
            if diff:
                raise FirstRunError(
                    f"{kind} {desired[key]} exists with other values ({'; '.join(diff)}); "
                    "disable it or change the configuration, setup does not overwrite"
                )
            log.append(f"unchanged {kind} {desired[key]}")
            return current
        status, body = api.call(
            "POST", f"{gov}/{kind}s", {"command_id": str(uuid.uuid4()), **desired}
        )
        if status not in (200, 201):
            raise FirstRunError(f"{kind} {desired[key]}: HTTP {status}: {body}")
        log.append(f"created {kind} {desired[key]}")
        return body

    versions: dict[str, int] = {}
    for connection in config["connections"]:
        created = reconcile(
            "connection",
            "connection_id",
            {
                "connection_id": connection["connection_id"],
                "brand": connection["brand"],
                "adapter_type": connection["adapter_type"],
                "endpoint": connection["endpoint"],
                "secret_reference": credential_reference(connection["connection_id"]),
                "region": connection.get("region"),
                "data_boundary": connection.get("data_boundary", "global"),
            },
        )
        if created.get("enabled") is False:
            raise FirstRunError(f"connection {connection['connection_id']} is disabled")
        versions[connection["connection_id"]] = int(created.get("version") or 1)
        replace = connection["connection_id"] in typed or rotate_keys
        if stored(connection["connection_id"]) and not (replace and given(connection)):
            log.append(f"kept credential {connection['connection_id']}")
            continue
        status, _ = api.call(
            "PUT",
            f"{cp}/{connection['connection_id']}",
            {"api_key": given(connection)},
        )
        if status not in (200, 201):
            raise FirstRunError(
                f"credential {connection['connection_id']}: HTTP {status}"
            )
        log.append(f"stored credential {connection['connection_id']} (key not shown)")
    revisions: dict[str, int] = {}
    for deployment in config["deployments"]:
        created = reconcile(
            "deployment",
            "deployment_id",
            {
                "deployment_id": deployment["deployment_id"],
                "connection_id": deployment["connection_id"],
                "connection_version": versions[deployment["connection_id"]],
                "model_id": deployment["model_id"],
                "model_family": deployment["model_family"],
                "max_context_tokens": deployment["max_context_tokens"],
                "max_output_tokens": deployment["max_output_tokens"],
                "structured_output": True,
            },
        )
        if created.get("status", "active") != "active":
            raise FirstRunError(
                f"deployment {deployment['deployment_id']} is {created.get('status')}"
            )
        revisions[deployment["deployment_id"]] = int(created.get("revision") or 1)
    for profile in config["profiles"]:
        created = reconcile(
            "profile",
            "bot_profile_id",
            {
                "bot_profile_id": profile["bot_profile_id"],
                "display_name": f"{profile['role']} (first run)",
                "deployment_id": profile["deployment_id"],
                "deployment_revision": revisions[profile["deployment_id"]],
                "prompt_version": "registry",
                "capabilities": [profile["role"]],
                "budget_policy": {
                    "max_input_tokens": budget.get("max_input_tokens", 120000),
                    "max_output_tokens": budget.get("max_output_tokens", 16000),
                },
                "enabled": False,
            },
        )
        if created.get("enabled"):
            log.append(f"active profile {profile['bot_profile_id']}")
            continue
        status, body = api.call(
            "POST",
            f"{gov}/profiles/{profile['bot_profile_id']}/activate",
            {"command_id": str(uuid.uuid4())},
        )
        if status not in (200, 201):
            raise FirstRunError(
                f"activate {profile['bot_profile_id']}: HTTP {status}: {body}"
            )
        log.append(f"activated profile {profile['bot_profile_id']}")
    return log


def environment_lines(config: Mapping[str, Any]) -> list[str]:
    lines = [f"export {p['env']}={p['bot_profile_id']}" for p in config["profiles"]]
    lines += [
        f"export DOR_TEST_DESIGNER_AGENT={config['agents']['test_designer']['agent']}",
        f"export DOR_CODER_AGENT={config['agents']['coder']['agent']}",
    ]
    return lines


# --------------------------------------------------------------------- #
# Driving the milestone
# --------------------------------------------------------------------- #
#: The pipeline must stand at the contracts gate: approved, not further.
#: A later state means the template code track ran, which the milestone replaces.
READY_STATE = "contracts_approved"


def approved_baseline(context: Mapping[str, Any], fingerprint: str) -> None:
    """Implementation starts only on an approved baseline (decision 49).

    The board's approval of the requirements gate must name this exact spec,
    and the spec must still pass the requirements validator. A spec that was
    approved before the validator existed, or changed after its approval, is
    refused; so is a ``status: approved`` that only the document claims.
    """
    from domain.requirements_readiness import assess

    approvals = [
        a
        for a in context.get("gate_approvals") or []
        if a.get("gate_id") == "gate_requirements_approval"
    ]
    if not any(a.get("requirements_fingerprint") == fingerprint for a in approvals):
        raise FirstRunError(
            "the requirements are not an approved baseline: the board's approval "
            "does not name this version of the requirements"
        )
    readiness = assess(context.get("requirements") or {})
    if not readiness["ready"]:
        raise FirstRunError(
            "the approved requirements no longer pass the requirements validator: "
            + "; ".join(f"{f['ref']}: {f['message']}" for f in readiness["blocking"][:3])
        )


def verified_pipeline(api: Api, workflow_id: str) -> dict[str, Any]:
    """The approved pipeline, read from DOR itself and checked for consistency.

    Every fingerprint the milestone binds to is recomputed from the content:
    the work plan, the contracts (the contract council's agreed proposal),
    the kravspec and the architecture. A status that does not add up is
    refused before anything has a side effect.
    """
    from domain.requirements_provenance import requirements_fingerprint
    from execution.role_dialogue import fingerprint

    status, body = api.call("GET", f"/pipeline/{workflow_id}")
    if status != 200:
        raise FirstRunError(f"pipeline {workflow_id}: HTTP {status}")
    if body.get("current_state") != READY_STATE:
        raise FirstRunError(
            f"pipeline {workflow_id} is {body.get('current_state')}, not {READY_STATE}"
        )
    status, gates = api.call("GET", f"/api/v1/pipeline-gates/{workflow_id}")
    if status != 200 or not any(
        "contract" in f"{g.get('id')} {g.get('name')}".lower() and g.get("resolved")
        for g in gates or []
    ):
        raise FirstRunError("the contracts gate is not resolved")
    context = body.get("context") or {}
    plan = context.get("work_plan")
    contracts_block = context.get("contracts") or {}
    proposal = ((contracts_block.get("council") or {}).get("proposal")) or None
    kravspec = context.get("requirements")
    architecture = ((context.get("architecture") or {}).get("council") or {}).get(
        "proposal"
    )
    ref = context.get("requirements_ref") or {}
    for name, value in (
        ("work plan", plan),
        ("contracts", proposal),
        ("kravspec", kravspec),
        ("architecture", architecture),
    ):
        if not isinstance(value, Mapping):
            raise FirstRunError(f"the pipeline has no {name} from its council")
    checks = {
        "work plan fingerprint": (
            plan.get("fingerprint"),
            fingerprint({k: v for k, v in plan.items() if k != "fingerprint"}),
        ),
        "contract fingerprint (plan)": (
            plan.get("contract_fingerprint"),
            fingerprint(proposal),
        ),
        "contract fingerprint (council)": (
            contracts_block.get("contract_fingerprint"),
            fingerprint(proposal),
        ),
        "kravspec fingerprint (plan)": (
            plan.get("requirements_fingerprint"),
            requirements_fingerprint(kravspec),
        ),
        "kravspec fingerprint (revision)": (
            ref.get("fingerprint"),
            requirements_fingerprint(kravspec),
        ),
        "architecture fingerprint": (
            plan.get("architecture_fingerprint"),
            fingerprint(architecture),
        ),
    }
    wrong = [name for name, (stated, actual) in checks.items() if stated != actual]
    if wrong:
        raise FirstRunError(f"the pipeline status does not add up: {', '.join(wrong)}")
    approved_baseline(context, requirements_fingerprint(kravspec))
    return {
        "workflow_id": workflow_id,
        "work_plan": plan,
        "contracts": dict(proposal),
        "requirements": kravspec,
        "architecture": architecture,
        "requirements_revision": ref.get("revision"),
        "binding": {name: stated for name, (stated, _) in checks.items()},
        "pipeline": {
            "tasks": body.get("tasks") or [],
            "jobs": body.get("jobs") or [],
            "gates": gates or [],
            "task_split": plan.get("task_split"),
        },
    }


def build_runner(repo: str, organization_id: str, config: Mapping[str, Any]):
    from api.dependencies import resolve_bot_model_for
    from execution.factory_backend import factory_backend
    from execution.milestone import MilestoneRunner
    from execution.package_control import (
        AgentChoice,
        PackageLine,
        default_package_control,
    )
    from execution.worker_adapter import WorkerAdapter
    from services.factory_workspace import FactoryWorkspaceManager

    problems = check_config(config)
    if problems:
        raise FirstRunError("; ".join(problems))
    backend = factory_backend(organization_id, require_dor=True)
    if backend.receipt_recorder is None:
        raise FirstRunError(
            "the first-run worker requires durable execution-receipt persistence"
        )
    print(f"run log: {backend.describe()}", file=sys.stderr)
    workspaces = FactoryWorkspaceManager(repo)
    control = default_package_control(organization_id, workspaces)
    if control is None:
        raise FirstRunError(
            "the package controls are not configured; run `env` and export the profiles"
        )

    from execution.factory_setup import FactorySetupError, agent_key, profile_for

    def profile(role: str, env: str):
        value = profile_for(organization_id, role, env)
        if not value:
            raise FirstRunError(
                f"no profile holds {role}: apply the factory setup under "
                "Administration → Fabriksopsætning"
            )
        return resolve_bot_model_for(organization_id, value)

    runner = MilestoneRunner(
        workspaces,
        PackageLine(
            WorkerAdapter(workspaces, backend.agent_logs),
            control,
            workspaces,
        ),
        control,
        backend.milestones,
        events=backend.events,
        receipt_recorder=backend.receipt_recorder,
        whole_controller=profile(
            "context_controller", "DOR_CONTEXT_CONTROLLER_BOT_PROFILE"
        ),
        governance={
            "system_architect": profile(
                "system_architect", "DOR_SYSTEM_ARCHITECT_BOT_PROFILE"
            ),
            "product_owner": profile("product_owner", "DOR_PRODUCT_OWNER_BOT_PROFILE"),
            "release_manager": profile(
                "release_manager", "DOR_RELEASE_MANAGER_BOT_PROFILE"
            ),
        },
    )

    def coder(package: Mapping[str, Any]) -> AgentChoice:
        slot = (
            "test_designer"
            if package.get("task_type") == "contract_foundation"
            else "coder"
        )
        try:
            agent, _brand, key = agent_key(organization_id, slot)
        except FactorySetupError as exc:
            raise FirstRunError(str(exc)) from exc
        return AgentChoice(agent, key)

    return runner, coder


def run_report(
    source: Mapping[str, Any], state: Mapping[str, Any] | None
) -> dict[str, Any]:
    """What ran automatically, what a human did, what was skipped, and what broke.

    Built from the pipeline (as read from DOR) and the milestone state; a
    "passed first run" means only what this report shows.
    """
    pipeline = source["pipeline"]
    jobs = pipeline["jobs"]
    roles = {j.get("role") for j in jobs}
    links = [
        {
            "link": "kravspec",
            "mode": "manual",
            "detail": f"revision {source.get('requirements_revision')}",
        },
        {
            "link": "architecture council",
            "mode": "automatic"
            if {"architect", "architecture_reviewer"} <= roles
            else "skipped",
        },
        {"link": "architecture gate", "mode": "human"},
        {
            "link": "contract council",
            "mode": "automatic"
            if {"contract_author", "context_controller"} <= roles
            else "skipped",
        },
        {
            "link": "task producer",
            "mode": "automatic"
            if pipeline["task_split"] == "task_producer"
            else "skipped (compiler default)",
        },
        {"link": "contracts gate", "mode": "human"},
    ]
    breaches: dict[str, int] = {}
    integration: list[dict[str, Any]] = []
    human: list[dict[str, Any]] = []
    tests: list[dict[str, Any]] = []
    rework = rebuilds = 0
    for sprint in (state or {}).get("sprints") or []:
        links.append(
            {
                "link": f"sprint {sprint['sprint']} run {sprint['run']} start",
                "mode": "automatic",
                "detail": sprint["status"],
            }
        )
        if sprint.get("suite"):
            tests.append(
                {
                    "at": f"sprint {sprint['sprint']} start",
                    "status": sprint["suite"].get("status"),
                    "ignored": sprint["suite"].get("ignored"),
                }
            )
        for task_id, result in (sprint.get("packages") or {}).items():
            links.append(
                {
                    "link": f"package {task_id}",
                    "mode": "automatic",
                    "detail": result.get("status"),
                }
            )
            earlier = (result.get("earlier") or {}).get("attempts") or []
            for attempt in [*earlier, *(result.get("attempts") or [])]:
                for finding in (attempt.get("control") or {}).get("findings") or []:
                    code = str(
                        finding.get("code") or finding.get("source") or "finding"
                    )
                    breaches[code] = breaches.get(code, 0) + 1
                rework += attempt.get("decision") == "rework"
                rebuilds += attempt.get("decision") == "regenerate"
            if result.get("redelivered"):
                integration.append(
                    {
                        "package": task_id,
                        "reason": (result.get("earlier") or {}).get("reason"),
                    }
                )
            if result.get("integrated_suite"):
                tests.append(
                    {
                        "at": f"integrate {task_id}",
                        "status": result["integrated_suite"].get("status"),
                    }
                )
        if sprint["status"] == "exception":
            integration.append(
                {"sprint": sprint["sprint"], "reason": sprint.get("reason")}
            )
        if sprint.get("reviewed_by"):
            human.append(
                {
                    "sprint": sprint["sprint"],
                    "decision": sprint["status"],
                    "by": sprint["reviewed_by"],
                    "note": sprint.get("review_note"),
                }
            )
            links.append(
                {
                    "link": f"sprint {sprint['sprint']} review",
                    "mode": "human",
                    "detail": sprint["status"],
                }
            )
    review = (state or {}).get("milestone_review")
    if review:
        links.append(
            {
                "link": "milestone review",
                "mode": "automatic",
                "detail": review.get("status"),
            }
        )
        if review.get("suite"):
            tests.append({"at": "milestone", "status": review["suite"].get("status")})
    if (state or {}).get("approved_by"):
        human.append({"milestone": "approved", "by": state["approved_by"]})
        links.append({"link": "milestone approval", "mode": "human"})
    if (state or {}).get("status") == "merged":
        links.append({"link": "merge to main", "mode": "human"})
        links.append({"link": "known-good tag and backup", "mode": "manual command"})
    return {
        "workflow_id": source["workflow_id"],
        "binding": source["binding"],
        "milestone_status": (state or {}).get("status"),
        "links": links,
        "contract_and_control_findings": dict(sorted(breaches.items())),
        "integration_failures": integration,
        "test_runs": tests,
        "rework_rounds": rework,
        "rebuilds": rebuilds,
        "human_interventions": human,
        "statistics": (review or {}).get("statistics"),
    }


def _follow(args: argparse.Namespace, config: Mapping[str, Any]) -> int:
    from execution.factory_follow import follow
    from services.factory_api_client import FactoryApi

    api = FactoryApi.from_environment(args.organization)
    if api is None:
        raise FirstRunError(
            "this worker is not registered with DOR; run register-worker first"
        )

    def build():
        runner, coder = build_runner(args.repo, args.organization, config)
        return runner, coder, runner._events

    print(
        f"following the board's commands for {args.organization} "
        f"(pipeline {args.workflow}); stop with Ctrl-C",
        file=sys.stderr,
    )
    handled = follow(
        api,
        organization_id=args.organization,
        workflow_id=args.workflow,
        build=build,
        verify=verified_pipeline,
        interval=args.interval,
        once=args.once,
    )
    print(f"{handled} command(s) handled", file=sys.stderr)
    return 0


WORKER_SETTINGS = (
    "DOR_API_URL",
    "DOR_FACTORY_WORKER_ID",
    "DOR_FACTORY_WORKER_CREDENTIAL",
)


def register_worker(
    api: Api, *, api_url: str, env_file: Path, service_id: str | None = None
) -> str:
    """Register this host's worker identity and store it in the settings file.

    The credential is generated here, sent to DOR once (DOR keeps a salted
    hash) and written only to ``env_file``; it is never printed.
    """
    import secrets
    import socket

    service = service_id or f"factory-{socket.gethostname().split('.')[0] or 'worker'}"
    lines = (
        env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    )
    existing = {
        line.split("=", 1)[0]: line.split("=", 1)[1]
        for line in lines
        if "=" in line and not line.lstrip().startswith("#")
    }
    if existing.get("DOR_FACTORY_WORKER_CREDENTIAL"):
        raise FirstRunError(
            f"{env_file} already holds a worker credential; this host is registered"
        )
    if not os.access(env_file if env_file.exists() else env_file.parent, os.W_OK):
        raise FirstRunError(f"cannot write {env_file}; run as the worker user")
    credential = secrets.token_urlsafe(48)
    status, body = api.call(
        "POST",
        f"/api/v1/factory/organizations/{api.organization_id}/workers",
        {"service_id": service, "credential": credential},
    )
    if status != 201:
        raise FirstRunError(f"DOR refused the worker registration: {status} {body}")
    values = {
        "DOR_API_URL": api_url.rstrip("/"),
        "DOR_FACTORY_WORKER_ID": service,
        "DOR_FACTORY_WORKER_CREDENTIAL": credential,
    }
    kept = [line for line in lines if line.split("=", 1)[0].strip() not in values]
    kept += ["# Factory worker identity (first_run register-worker)"]
    kept += [f"{k}={v}" for k, v in values.items()]
    # Written in place: the worker owns the file, not the directory it is in.
    env_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
    os.chmod(env_file, 0o600)
    return (
        f"registered worker {service} for {api.organization_id}; "
        f"credential stored in {env_file} (not shown)"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="First end-to-end run (DOR step 8a).")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("env")
    s = sub.add_parser("setup")
    s.add_argument("--api", required=True)
    s.add_argument("--organization", required=True)
    s.add_argument("--rotate-keys", action="store_true")
    r = sub.add_parser(
        "register-worker",
        help="register this host as the factory worker and store its credential",
    )
    r.add_argument("--api", required=True)
    r.add_argument("--organization", required=True)
    r.add_argument("--service-id", default=None)
    r.add_argument("--env-file", default="/etc/dor/worker.env")
    f = sub.add_parser(
        "follow",
        help="carry out the board's commands from the GUI (run on the worker)",
    )
    f.add_argument("--organization", required=True)
    f.add_argument("--workflow", required=True)
    f.add_argument("--repo", required=True)
    f.add_argument("--interval", type=float, default=10.0)
    f.add_argument("--once", action="store_true", help="stop when no command is left")
    y = sub.add_parser(
        "readiness",
        help="verify this host before the first run starts (CLIs, sandbox, roles, rules)",
    )
    y.add_argument("--json", action="store_true", dest="as_json")
    y.add_argument(
        "--no-clis", action="store_true", help="skip the agent CLI probes"
    )
    y.add_argument(
        "--no-sandbox", action="store_true", help="skip the sandbox selftest"
    )
    for name in ("start", "sprint", "finish", "report"):
        p = sub.add_parser(name)
        p.add_argument("--api", required=True)
        p.add_argument("--organization", required=True)
        p.add_argument(
            "--workflow",
            required=True,
            help="the pipeline, read from DOR at the contracts gate",
        )
        if name != "report":
            p.add_argument("--repo", required=True)
            p.add_argument("--actor", required=True)
        if name == "start":
            p.add_argument(
                "--review-mode", choices=("daily", "exceptions"), default="daily"
            )
        if name == "sprint":
            p.add_argument("--number", type=int, required=True)
    args = parser.parse_args(argv)
    config = load_config(Path(args.config))
    try:
        if args.command == "check":
            report = assignment_report(config)
            for problem in report["problems"]:
                print(f"problem: {problem}")
            for warning in report["warnings"]:
                print(f"warning: {warning}")
            if not report["problems"]:
                print("the role assignment allows the first run")
            return 1 if report["problems"] else 0
        if args.command == "env":
            print("\n".join(environment_lines(config)))
            return 0
        if args.command == "readiness":
            from execution.readiness import readiness_report
            from execution.worker_adapter import AGENT_COMMANDS

            report = readiness_report(
                config,
                AGENT_COMMANDS,
                probe_clis=not args.no_clis,
                probe_sandbox=not args.no_sandbox,
            )
            if args.as_json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                for problem in report["problems"]:
                    print(f"problem: {problem}")
                for warning in report["warnings"]:
                    print(f"warning: {warning}")
                if report["ok"]:
                    print("the first run may start: every section verified")
            return 0 if report["ok"] else 1
        if args.command == "follow":
            return _follow(args, config)
        token = os.getenv("DOR_API_TOKEN", "").strip()
        if not token:
            raise FirstRunError("set DOR_API_TOKEN (POST /auth/token)")
        api = Api(args.api, token, args.organization)
        if args.command == "register-worker":
            print(
                register_worker(
                    api,
                    api_url=args.api,
                    env_file=Path(args.env_file),
                    service_id=args.service_id,
                )
            )
            return 0
        if args.command == "setup":
            problems = check_config(config)
            if problems:
                raise FirstRunError("; ".join(problems))
            print("\n".join(setup(config, api, rotate_keys=args.rotate_keys)))
            return 0
        # Read and verify the pipeline from DOR on every command, so a change
        # upstream is caught before the next side effect.
        source = verified_pipeline(api, args.workflow)
        plan = source["work_plan"]
        milestone = str(plan["milestone_id"])
        if args.command == "report":
            from execution.factory_backend import factory_backend
            from execution.milestone import MilestoneError

            try:
                state = factory_backend(args.organization, echo=False).milestones.get(
                    milestone
                )
            except MilestoneError:
                state = None
            print(json.dumps(run_report(source, state), indent=2, sort_keys=True))
            return 0
        runner, coder = build_runner(args.repo, args.organization, config)
        if args.command == "start":
            state = runner.start(
                plan,
                requirements_fingerprint=source["binding"][
                    "kravspec fingerprint (plan)"
                ],
                actor=args.actor,
                review_mode=args.review_mode,
            )
        elif args.command == "sprint":
            state = runner.start_sprint(milestone, args.number, actor=args.actor)
            if state["sprints"][-1]["status"] == "started":
                state = runner.run_sprint(
                    milestone,
                    args.number,
                    plan,
                    source["contracts"],
                    source["requirements"],
                    coder=coder,
                    fresh_coder=None,
                    execution_id=args.workflow,
                    organization_id=args.organization,
                    actor_id=args.actor,
                    architecture=source["architecture"],
                    workflow_id=args.workflow,
                )
        else:
            state = runner.finish(
                milestone,
                source["contracts"],
                source["requirements"],
                organization_id=args.organization,
                actor_id=args.actor,
                architecture=source["architecture"],
            )
    except FirstRunError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {k: state.get(k) for k in ("milestone_id", "status", "branch")}
            | {"last_sprint": (state.get("sprints") or [{}])[-1].get("status")},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
