"""Requirement versions and baselines of a project (decision 49).

Real (SQLite) DOR database migrated to head, so migration 039 runs too.
"""

from __future__ import annotations

import yaml

from tests.api.test_factory_runs import _project, setup  # noqa: F401 - fixture
from tests.kravspec_fixtures import ready_spec

BASE = "/api/v1/factory/organizations/org-a/projects/husregel/requirements"
ALICE = {"Authorization": "Bearer token-alice"}  # admin: the board
CAROL = {"Authorization": "Bearer token-carol"}  # member
READY = ready_spec(
    {
        "project_name": "husregel",
        "project_description": "Register",
        "requirements": [{"id": "REG-01", "description": "Regler", "acceptance_criteria": ["POST /rules giver 201"]}],
    }
)


def body(spec) -> dict:
    return {"spec_yaml": yaml.safe_dump(spec, allow_unicode=True)}


def test_a_draft_becomes_the_baseline_only_by_the_board_and_only_when_ready(setup) -> None:  # noqa: F811
    client, sessions = setup
    _project(sessions, "husregel", "Husregel-register")
    assert client.get(BASE, headers=CAROL).json() == {"project_id": "husregel", "baseline": None, "versions": []}

    not_ready = dict(READY, scope=[])
    draft = client.post(BASE, json=body(not_ready), headers=CAROL)
    assert draft.status_code == 201, draft.text
    assert draft.json()["version"] == 1 and draft.json()["ready"] is False
    assert client.post(BASE, json=body(READY), headers=CAROL).status_code == 409  # one open version
    assert client.post(f"{BASE}/1/submit", headers=CAROL).status_code == 200

    # Frozen once submitted; the board cannot approve what is not ready.
    assert client.put(f"{BASE}/1", json=body(READY), headers=CAROL).status_code == 409
    assert client.post(f"{BASE}/1/decide", json={"decision": "approved"}, headers=CAROL).status_code == 403
    refused = client.post(f"{BASE}/1/decide", json={"decision": "approved"}, headers=ALICE)
    assert refused.status_code == 409 and refused.json()["detail"]["error"] == "requirements_not_ready"

    assert client.post(f"{BASE}/1/reopen", headers=CAROL).status_code == 200
    fixed = client.put(f"{BASE}/1", json=body(READY), headers=CAROL).json()
    assert fixed["ready"] is True
    client.post(f"{BASE}/1/submit", headers=CAROL)
    approved = client.post(f"{BASE}/1/decide", json={"decision": "approved", "note": "ok"}, headers=ALICE).json()
    assert (approved["status"], approved["decided_by"]) == ("approved", "alice")
    assert client.get(BASE, headers=CAROL).json()["baseline"] == 1
    assert client.put(f"{BASE}/1", json=body(READY), headers=CAROL).status_code == 409  # never changed


def test_a_change_is_a_new_version_and_shows_what_it_changes(setup) -> None:  # noqa: F811
    client, sessions = setup
    _project(sessions, "husregel", "Husregel-register")
    client.post(BASE, json=body(READY), headers=CAROL)
    client.post(f"{BASE}/1/submit", headers=CAROL)
    client.post(f"{BASE}/1/decide", json={"decision": "approved"}, headers=ALICE)

    changed = ready_spec(
        {
            **READY,
            "requirements": [
                {"id": "REG-01", "description": "Regler med revisioner", "acceptance_criteria": ["AC-REG-01-1: ny"]},
                {"id": "REG-02", "description": "Versioner", "acceptance_criteria": ["en version"]},
            ],
        }
    )
    second = client.post(BASE, json=body(changed), headers=CAROL).json()
    assert (second["version"], second["based_on"]) == (2, 1)
    shown = client.get(f"{BASE}/2", headers=CAROL).json()
    assert shown["diff"] == {"added": ["REG-02"], "changed": ["REG-01"], "removed": []}
    client.post(f"{BASE}/2/submit", headers=CAROL)
    client.post(f"{BASE}/2/decide", json={"decision": "approved"}, headers=ALICE)
    statuses = {v["version"]: v["status"] for v in client.get(BASE, headers=CAROL).json()["versions"]}
    assert statuses == {2: "approved", 1: "superseded"}

    client.post(BASE, json=body(READY), headers=CAROL)
    client.post(f"{BASE}/3/submit", headers=CAROL)
    rejected = client.post(f"{BASE}/3/decide", json={"decision": "rejected"}, headers=ALICE).json()
    assert rejected["status"] == "rejected"
    assert client.get(BASE, headers=CAROL).json()["baseline"] == 2


def test_requirements_belong_to_a_project_of_the_organization(setup) -> None:  # noqa: F811
    client, sessions = setup
    assert client.get(BASE, headers=CAROL).status_code == 404
    _project(sessions, "husregel", "Husregel-register")
    assert client.post(BASE, json={"spec_yaml": "- a list"}, headers=CAROL).status_code == 422
    assert client.post(BASE, json={"spec_yaml": "a: [unclosed"}, headers=CAROL).status_code == 422
    assert client.get(BASE, headers={"Authorization": "Bearer token-bob"}).status_code == 403


CR = "/api/v1/factory/organizations/org-a/projects/husregel/change-requests"


def approve(client, version) -> None:
    client.post(f"{BASE}/{version}/submit", headers=CAROL)
    assert client.post(f"{BASE}/{version}/decide", json={"decision": "approved"}, headers=ALICE).status_code == 200


def test_a_change_request_becomes_a_draft_and_is_settled_with_the_version(setup) -> None:  # noqa: F811
    client, sessions = setup
    _project(sessions, "husregel", "Husregel-register")
    asked = client.post(CR, json={"title": "Regler skal kunne udfases", "description": "Fordi"}, headers=CAROL)
    assert asked.status_code == 201 and asked.json()["request_id"] == "CR-1"
    # Nothing to change before there is a baseline.
    refused = client.post(f"{CR}/CR-1/decide", json={"decision": "take_in"}, headers=ALICE)
    assert refused.status_code == 409 and "baseline" in refused.json()["detail"]["message"]

    client.post(BASE, json=body(READY), headers=CAROL)
    approve(client, 1)
    assert client.post(f"{CR}/CR-1/decide", json={"decision": "take_in"}, headers=CAROL).status_code == 403
    taken = client.post(f"{CR}/CR-1/decide", json={"decision": "take_in"}, headers=ALICE).json()
    assert (taken["status"], taken["requirement_version"]) == ("in_version", 2)
    draft = client.get(f"{BASE}/2", headers=CAROL).json()
    assert (draft["status"], draft["based_on"], draft["source"], draft["change_request"]) == ("draft", 1, "change_request", "CR-1")
    assert draft["spec"] == READY  # starts as the baseline

    # A second request joins the same draft.
    client.post(CR, json={"title": "Og en mere"}, headers=CAROL)
    assert client.post(f"{CR}/CR-2/decide", json={"decision": "take_in"}, headers=ALICE).json()["requirement_version"] == 2

    # The version is rejected: the requests wait again, nothing is lost.
    client.post(f"{BASE}/2/submit", headers=CAROL)
    client.post(f"{BASE}/2/decide", json={"decision": "rejected"}, headers=ALICE)
    statuses = {r["request_id"]: (r["status"], r["requirement_version"]) for r in client.get(CR, headers=CAROL).json()}
    assert statuses == {"CR-1": ("received", None), "CR-2": ("received", None)}

    client.post(f"{CR}/CR-1/decide", json={"decision": "take_in"}, headers=ALICE)
    approve(client, 3)
    settled = {r["request_id"]: r["status"] for r in client.get(CR, headers=CAROL).json()}
    assert settled == {"CR-1": "approved", "CR-2": "received"}
    no_reason = client.post(f"{CR}/CR-2/decide", json={"decision": "rejected"}, headers=ALICE)
    assert no_reason.status_code == 409
    rejected = client.post(f"{CR}/CR-2/decide", json={"decision": "rejected", "note": "uden for scope"}, headers=ALICE)
    assert rejected.json()["status"] == "rejected"
    assert client.post(f"{CR}/CR-2/decide", json={"decision": "take_in"}, headers=ALICE).status_code == 409


def test_the_board_sees_the_consequences_before_it_decides(setup, monkeypatch) -> None:  # noqa: F811
    from execution import factory_follow

    client, sessions = setup
    _project(sessions, "husregel", "Husregel-register")
    client.post(BASE, json=body(READY), headers=CAROL)
    approve(client, 1)
    assert client.get(f"{BASE}/1/impact", headers=CAROL).json()["based_on"] is None

    changed = ready_spec({**READY, "requirements": [{"id": "REG-01", "description": "Regler med udfasning", "acceptance_criteria": ["AC-REG-01-1: ny"]}]})
    client.post(BASE, json=body(changed), headers=CAROL)
    alone = client.get(f"{BASE}/2/impact", headers=CAROL).json()
    assert alone["diff"]["changed"] == ["REG-01"] and alone["has_pipeline"] is False

    contracts = {"modules": [{"module_id": "rules", "requirement_ids": ["REG-01"]}],
                 "acceptance_criteria": [{"id": "AC-REG-01-1", "requirement_id": "REG-01"}]}
    plan = {"milestone_id": "husregel-M1", "packages": [{"logical_task_id": "T0", "requirement_ids": ["REG-01"]}]}
    monkeypatch.setattr(
        factory_follow,
        "organization_pipelines",
        lambda dor, org: [{"workflow_id": "wf", "updated_at": "1", "context": {
            "project_id": "husregel", "contracts": {"council": {"proposal": contracts}}, "work_plan": plan}}],
    )
    traced = client.get(f"{BASE}/2/impact", headers=CAROL).json()
    assert traced["contracts"]["modules"] == ["rules"]
    assert traced["packages"]["replan"] == ["T0"]  # the milestone has not started
    assert traced["milestone"]["applies"] == "ved næste pipeline"
