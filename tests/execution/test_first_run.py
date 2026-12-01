"""Completion plan step 8a: the first run's role assignment, setup and backup."""

from __future__ import annotations

import copy
import json

import pytest

from execution.first_run import (
    FirstRunError,
    assignment_report,
    check_config,
    environment_lines,
    load_config,
    run_report,
    setup,
    verified_pipeline,
)
from services.offsite_backup import OffsiteBackup, OffsiteBackupError


def test_the_shipped_assignment_allows_the_first_run() -> None:
    report = assignment_report(load_config())
    assert report["problems"] == []
    # Governance roles on one producer control each other only in the catalog, not in this run.
    assert all("not exercised" in w for w in report["warnings"])


def _with(change):
    config = copy.deepcopy(load_config())
    change(config)
    return config


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda c: c["agents"]["coder"].update(brand="anthropic"),
            "test designer's producer",
        ),
        (
            lambda c: c["agents"]["coder"].update(brand="mistral"),
            "code_auditor controls coder",
        ),
        (
            lambda c: next(
                p for p in c["profiles"] if p["role"] == "architecture_reviewer"
            ).update(deployment_id="claude-opus"),
            "architecture_reviewer controls architect",
        ),
        (
            lambda c: next(
                p for p in c["profiles"] if p["role"] == "product_owner"
            ).update(deployment_id="claude-opus"),
            "product_owner judges code built by test_designer",
        ),
        (
            lambda c: c["profiles"][1].update(env=c["profiles"][0]["env"]),
            "share an environment variable",
        ),
        (
            lambda c: c["profiles"][0].update(deployment_id="ghost"),
            "unknown deployment",
        ),
        (lambda c: c["profiles"][0].update(role="ghost"), "not a role in the catalog"),
    ],
)
def test_an_unsafe_assignment_is_refused(change, message) -> None:
    assert any(message in p for p in check_config(_with(change)))


class FakeApi:
    """A stateful stand-in for the DOR API: lists, creates, credentials, pipeline."""

    organization_id = "org-1"

    def __init__(self, pipeline=None, gates=None):
        self.calls = []
        self.entries = {"connections": [], "deployments": [], "profiles": []}
        self.keys = {}
        self.pipeline = pipeline
        self.gates = gates or []

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        kind = path.rsplit("/", 1)[-1]
        if method == "GET" and kind in self.entries:
            return 200, list(self.entries[kind])
        if method == "POST" and kind in self.entries:
            entry = {k: v for k, v in body.items() if k != "command_id"}
            entry.setdefault("enabled", True)
            entry.update(version=1, revision=1, status="active")
            self.entries[kind].append(entry)
            return 201, entry
        if path.endswith("/activate"):
            profile_id = path.split("/")[-2]
            next(
                p for p in self.entries["profiles"] if p["bot_profile_id"] == profile_id
            )["enabled"] = True
            return 200, {}
        if "bot-provider-credentials" in path:
            connection = path.rsplit("/", 1)[-1]
            if method == "PUT":
                self.keys[connection] = body["api_key"]
                return 200, {"credential_configured": True}
            return 200, {"credential_configured": connection in self.keys}
        if path.startswith("/pipeline/"):
            return (200, self.pipeline) if self.pipeline else (404, None)
        if path.startswith("/api/v1/pipeline-gates/"):
            return 200, self.gates
        return 404, None


KEYS = {
    "ANTHROPIC_API_KEY": "sk-ant-secret-1",
    "MISTRAL_API_KEY": "mistral-secret-2",
    "OPENAI_API_KEY": "sk-openai-secret-3",
}


def test_setup_creates_the_catalog_and_never_shows_a_key() -> None:
    api = FakeApi()
    log = setup(load_config(), api, KEYS)
    assert sum(1 for line in log if line.startswith("activated profile")) == 10
    assert api.keys == {
        "anthropic-api": "sk-ant-secret-1",
        "mistral-api": "mistral-secret-2",
        "openai-api": "sk-openai-secret-3",
    }
    assert "secret" not in json.dumps(log)
    assert {
        p["budget_policy"]["max_input_tokens"] for p in api.entries["profiles"]
    } == {120000}


def test_setup_runs_again_without_changing_anything() -> None:
    api = FakeApi()
    setup(load_config(), api, KEYS)
    writes = sum(1 for m, _, _ in api.calls if m in {"POST", "PUT"})
    log = setup(
        load_config(), api, {k: "other" for k in KEYS}
    )
    assert sum(1 for m, _, _ in api.calls if m in {"POST", "PUT"}) == writes
    assert all(
        line.startswith(("unchanged", "kept credential", "active profile"))
        for line in log
    )
    assert api.keys["anthropic-api"] == "sk-ant-secret-1"  # kept unless rotated
    setup(
        load_config(),
        api,
        {k: "rotated" for k in KEYS},
        rotate_keys=True,
    )
    assert api.keys["anthropic-api"] == "rotated"


def test_an_existing_entry_with_other_values_stops_setup() -> None:
    """Review finding: a 409 must not let an old, different configuration through."""
    api = FakeApi()
    setup(load_config(), api, KEYS)
    api.entries["deployments"][0]["model_id"] = "claude-old-model"
    with pytest.raises(FirstRunError, match="exists with other values.*model_id"):
        setup(load_config(), api, KEYS)
    api = FakeApi()
    setup(load_config(), api, KEYS)
    api.entries["connections"][1]["endpoint"] = "https://evil.example/v1"
    with pytest.raises(FirstRunError, match="endpoint"):
        setup(load_config(), api, KEYS)


def test_setup_needs_every_key_first() -> None:
    api = FakeApi()
    with pytest.raises(FirstRunError, match="mistral-api.*MISTRAL_API_KEY"):
        setup(load_config(), api, {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"})
    # Nothing is created before every key is there (only looked up).
    assert {m for m, _, _ in api.calls} == {"GET"}


def test_keys_typed_in_the_web_app_are_stored_and_stored_keys_kept() -> None:
    api = FakeApi()
    setup(
        load_config(),
        api,
        {},
        keys={"anthropic-api": "typed-a", "mistral-api": "typed-m", "openai-api": "typed-o"},
    )
    assert api.keys["openai-api"] == "typed-o"
    # Again with only one new key: that one replaced, the others kept.
    log = setup(load_config(), api, {}, keys={"mistral-api": "typed-m2"})
    assert api.keys == {
        "anthropic-api": "typed-a",
        "mistral-api": "typed-m2",
        "openai-api": "typed-o",
    }
    assert "kept credential anthropic-api" in log
    assert "typed" not in " ".join(log)


# --------------------------------------------------------------------- #
# The pipeline as DOR reports it
# --------------------------------------------------------------------- #
def approved_pipeline():
    from domain.requirements_provenance import requirements_fingerprint
    from execution.role_dialogue import fingerprint
    from execution.task_compiler import compile_work_plan
    from tests.execution.test_contract_council import KRAVSPEC as RAW, contracts
    from tests.kravspec_fixtures import ready_spec

    KRAVSPEC = ready_spec(RAW)

    architecture = {"modules": [{"module_id": "rules"}, {"module_id": "metrics"}]}
    plan = compile_work_plan(
        contracts(),
        workflow_id="wf-1",
        organization_id="org-1",
        contract_fingerprint=fingerprint(contracts()),
        architecture_fingerprint=fingerprint(architecture),
        requirements_fingerprint=requirements_fingerprint(KRAVSPEC),
    )
    return copy.deepcopy(
        {
            "workflow_id": "wf-1",
            "current_state": "contracts_approved",
            "tasks": [],
            "jobs": [
                {"role": r}
                for r in (
                    "architect",
                    "architecture_reviewer",
                    "contract_author",
                    "context_controller",
                )
            ],
            "context": {
                "work_plan": plan,
                "contracts": {
                    "contract_fingerprint": fingerprint(contracts()),
                    "council": {"proposal": contracts()},
                    "openapi": {},
                },
                "requirements": KRAVSPEC,
                "requirements_ref": {
                    "revision": 1,
                    "fingerprint": requirements_fingerprint(KRAVSPEC),
                },
                "architecture": {"council": {"proposal": architecture}},
                # Decision 49: the board approved this exact version.
                "gate_approvals": [
                    {
                        "gate_id": "gate_requirements_approval",
                        "decision": "approved",
                        "requirements_fingerprint": requirements_fingerprint(KRAVSPEC),
                    }
                ],
            },
        }
    )


GATES = [{"id": "contracts_gate", "name": "Contracts approval", "resolved": True}]


def test_the_pipeline_is_read_from_dor_and_every_fingerprint_is_recomputed() -> None:
    source = verified_pipeline(FakeApi(approved_pipeline(), GATES), "wf-1")
    assert set(source["binding"]) == {
        "work plan fingerprint",
        "contract fingerprint (plan)",
        "contract fingerprint (council)",
        "kravspec fingerprint (plan)",
        "kravspec fingerprint (revision)",
        "architecture fingerprint",
    }
    # The milestone gets the agreed contracts, not the derived extras (openapi, ...).
    from tests.execution.test_contract_council import contracts

    assert source["contracts"] == contracts()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda p: p["context"]["requirements"].update(project_name="tampered"),
            "kravspec fingerprint",
        ),
        (
            lambda p: p["context"]["contracts"]["council"]["proposal"]["modules"].pop(),
            "contract fingerprint",
        ),
        (
            lambda p: p["context"]["work_plan"]["packages"].pop(),
            "work plan fingerprint",
        ),
        (
            lambda p: p["context"]["architecture"]["council"]["proposal"].update(
                extra=1
            ),
            "architecture fingerprint",
        ),
        (
            lambda p: p["context"]["requirements_ref"].update(fingerprint="0" * 64),
            "kravspec fingerprint \\(revision\\)",
        ),
        (lambda p: p.update(current_state="code_generating"), "not contracts_approved"),
        (lambda p: p["context"].pop("work_plan"), "no work plan"),
    ],
)
def test_a_pipeline_that_does_not_add_up_is_refused(change, message) -> None:
    pipeline = approved_pipeline()
    change(pipeline)
    with pytest.raises(FirstRunError, match=message):
        verified_pipeline(FakeApi(pipeline, GATES), "wf-1")


def test_an_unresolved_contracts_gate_is_refused() -> None:
    with pytest.raises(FirstRunError, match="contracts gate"):
        verified_pipeline(
            FakeApi(
                approved_pipeline(),
                [{"id": "contracts_gate", "name": "x", "resolved": False}],
            ),
            "wf-1",
        )


def test_the_run_report_separates_automatic_human_and_skipped() -> None:
    source = verified_pipeline(FakeApi(approved_pipeline(), GATES), "wf-1")
    state = {
        "status": "awaiting_approval",
        "sprints": [
            {
                "sprint": 1,
                "run": 1,
                "status": "approved",
                "reviewed_by": "pm",
                "suite": {"status": "passed", "ignored": []},
                "packages": {
                    "contract-foundation": {
                        "status": "merged",
                        "redelivered": True,
                        "earlier": {
                            "reason": "the full suite fails on the integrated milestone",
                            "attempts": [],
                        },
                        "integrated_suite": {"status": "passed"},
                        "attempts": [
                            {
                                "decision": "rework",
                                "control": {
                                    "findings": [{"code": "criterion_without_test"}]
                                },
                            },
                            {"decision": "passed", "control": {"findings": []}},
                        ],
                    }
                },
            }
        ],
        "milestone_review": {"status": "passed", "suite": {"status": "passed"}},
    }
    report = run_report(source, state)
    modes = {link["link"]: link["mode"] for link in report["links"]}
    assert modes["architecture council"] == "automatic"
    assert modes["task producer"] == "skipped (compiler default)"
    assert modes["contracts gate"] == "human" and modes["sprint 1 review"] == "human"
    assert report["contract_and_control_findings"] == {"criterion_without_test": 1}
    assert report["rework_rounds"] == 1
    assert report["integration_failures"] == [
        {
            "package": "contract-foundation",
            "reason": "the full suite fails on the integrated milestone",
        }
    ]
    assert [t["at"] for t in report["test_runs"]] == [
        "sprint 1 start",
        "integrate contract-foundation",
        "milestone",
    ]
    assert report["human_interventions"] == [
        {"sprint": 1, "decision": "approved", "by": "pm", "note": None}
    ]


def test_environment_lines_name_every_profile() -> None:
    lines = environment_lines(load_config())
    assert "export DOR_SECURITY_REVIEWER_BOT_PROFILE=fr-security-reviewer" in lines
    assert "export DOR_CODER_AGENT=codex" in lines


class FakeBucket:
    def __init__(self, corrupt=False):
        self.objects = {}
        self.corrupt = corrupt

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            error = Exception("not found")
            error.response = {"Error": {"Code": "404"}}
            raise error
        body, meta = self.objects[Key]
        return {
            "ContentLength": len(body) - (1 if self.corrupt else 0),
            "Metadata": meta,
        }

    def put_object(self, Bucket, Key, Body, Metadata):
        self.objects[Key] = (Body.read(), dict(Metadata))


def test_offsite_backup_is_verified_and_never_overwritten(tmp_path) -> None:
    bundle = tmp_path / "M1.bundle"
    bundle.write_bytes(b"bundle")
    bucket = FakeBucket()
    backup = OffsiteBackup(bucket, "dor-backup")
    [uploaded] = backup.upload("M1", [bundle])
    assert uploaded["key"] == "dor/M1/M1.bundle" and len(uploaded["sha256"]) == 64
    with pytest.raises(OffsiteBackupError, match="never overwritten"):
        backup.upload("M1", [bundle])
    with pytest.raises(OffsiteBackupError, match="intact"):
        OffsiteBackup(FakeBucket(corrupt=True), "b").upload("M1", [bundle])


def test_offsite_backup_configuration_is_all_or_nothing(monkeypatch) -> None:
    for name in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY"):
        monkeypatch.delenv(f"DOR_BACKUP_S3_{name}", raising=False)
    assert OffsiteBackup.from_environment() is None
    monkeypatch.setenv("DOR_BACKUP_S3_BUCKET", "b")
    with pytest.raises(OffsiteBackupError, match="ENDPOINT"):
        OffsiteBackup.from_environment()


def test_register_worker_stores_the_credential_without_showing_it(tmp_path) -> None:
    from execution.first_run import FirstRunError, register_worker

    sent = []

    class FakeApi:
        organization_id = "org-1"

        def call(self, method, path, body=None):
            sent.append((method, path, body))
            return 201, {"service_id": body["service_id"]}

    env = tmp_path / "worker.env"
    env.write_text("OPENAI_API_KEY=sk-keep\nDOR_API_URL=http://old\n")
    env.chmod(0o600)
    message = register_worker(
        FakeApi(),
        api_url="http://localhost:8000/",
        env_file=env,
        service_id="factory-athos",
    )
    method, path, body = sent[0]
    assert (method, path) == ("POST", "/api/v1/factory/organizations/org-1/workers")
    assert len(body["credential"]) >= 32 and body["credential"] not in message
    lines = env.read_text().splitlines()
    assert "OPENAI_API_KEY=sk-keep" in lines
    assert "DOR_API_URL=http://localhost:8000" in lines
    assert "DOR_API_URL=http://old" not in lines
    assert f"DOR_FACTORY_WORKER_CREDENTIAL={body['credential']}" in lines
    assert env.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FirstRunError, match="already holds a worker credential"):
        register_worker(FakeApi(), api_url="http://x", env_file=env)



def test_implementation_starts_only_on_an_approved_baseline() -> None:
    """Decision 49: the board's approval must name this version of the requirements."""
    import pytest as _pytest

    from execution.first_run import FirstRunError

    for change, reason in (
        (lambda c: c.pop("gate_approvals"), "not an approved baseline"),
        (
            lambda c: c["gate_approvals"][0].update(requirements_fingerprint="0" * 64),
            "not an approved baseline",
        ),
        (lambda c: c["gate_approvals"][0].pop("requirements_fingerprint"), "not an approved baseline"),
    ):
        body = approved_pipeline()
        change(body["context"])
        with _pytest.raises(FirstRunError, match=reason):
            verified_pipeline(FakeApi(body, GATES), "wf-1")
