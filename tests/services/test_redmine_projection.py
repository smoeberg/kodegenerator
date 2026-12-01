"""Redmine shows the project; DOR decides (decision 44)."""

from __future__ import annotations

import pytest

from services import redmine_projection as rp

SPEC = {
    "project_description": "Et register over husregler.",
    "version": "1.0",
    "requirements": [
        {"id": "REG-01", "description": "En regel har et stabilt id.", "acceptance_criteria": ["AC-1: POST /rules giver 201"]},
        {"id": "REG-02", "description": "En ændring giver en ny revision."},
    ],
    "non_functional_requirements": [{"id": "NFR-01", "description": "Testsuiten består."}],
}
PLAN = {
    "milestone_id": "husregel-M1",
    "packages": [
        {"logical_task_id": "T0", "description": "Fundament", "sprint": 1, "requirement_ids": ["REG-01"]},
        {"logical_task_id": "T1", "description": "Revisioner", "sprint": 2, "requirement_ids": ["REG-02"], "dependency_ids": ["T0"]},
    ],
}


def pipelines(plan=True):
    context = {"project_id": "uuid-1", "requirements": SPEC}
    if plan:
        context["work_plan"] = PLAN
    return [{"workflow_id": "wf", "updated_at": "2026-12-01", "context": context}]


def test_the_view_has_requirements_milestones_and_tasks() -> None:
    want = rp.desired({"key": "husregel", "name": "Husregel-register"}, pipelines(), [])
    assert want["identifier"] == "husregel" and want["name"] == "Husregel-register"
    assert set(want["issues"]) == {"req:REG-01", "req:REG-02", "req:NFR-01", "pkg:husregel-M1:T0", "pkg:husregel-M1:T1"}
    assert "AC-1" in want["issues"]["req:REG-01"]["description"]
    assert want["issues"]["pkg:husregel-M1:T1"]["version"] == "husregel-M1"
    assert want["versions"]["husregel-M1"]["state"] == "open"
    before_plan = rp.desired({"key": "husregel", "name": "x"}, pipelines(plan=False), [])
    assert set(before_plan["issues"]) == {"req:REG-01", "req:REG-02", "req:NFR-01"}

    running = {"milestone_id": "husregel-M1", "status": "running", "packages": {"T0": {"status": "merged"}, "T1": {"status": "rework"}}}
    want = rp.desired({"key": "husregel", "name": "x"}, pipelines(), [running])
    assert want["issues"]["pkg:husregel-M1:T0"]["state"] == "done"
    assert want["issues"]["pkg:husregel-M1:T1"]["state"] == "working"
    assert want["issues"]["req:REG-01"]["state"] == "open"  # done only when the milestone is merged
    merged = {**running, "status": "merged", "packages": {"T0": {"status": "merged"}, "T1": {"status": "merged"}}}
    want = rp.desired({"key": "husregel", "name": "x"}, pipelines(), [merged])
    assert want["versions"]["husregel-M1"]["state"] == "done"
    assert want["issues"]["req:REG-01"]["state"] == "done"
    assert want["issues"]["req:NFR-01"]["state"] == "open"


def test_identifiers_follow_redmines_rules() -> None:
    assert rp.identifier("Husregel_register") == "husregel_register"
    assert rp.identifier("2026-plan") == "p-2026-plan"
    assert len(rp.identifier("a" * 200)) == 100


class Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body
        self.content = b"x" if body is not None else b""

    def json(self):
        return self._body


class FakeRedmine:
    def __init__(self, trackers=("Krav", "Opgave", "Kravændring")):
        self.trackers = [{"id": i + 1, "name": n} for i, n in enumerate(trackers)]
        self.projects, self.versions, self.issues = {}, {}, {}
        self.writes = []
        self.next = 100

    def _id(self):
        self.next += 1
        return self.next

    def request(self, method, url, headers=None, json=None, timeout=None):
        assert headers["X-Redmine-API-Key"] == "admin-key"
        path = url.split("redmine.test", 1)[1]
        if method != "GET":
            self.writes.append((method, path, json))
        if path == "/trackers.json":
            return Response(200, {"trackers": self.trackers})
        if path == "/issue_statuses.json":
            return Response(200, {"issue_statuses": [
                {"id": 1, "name": "New", "is_closed": False},
                {"id": 2, "name": "In Progress", "is_closed": False},
                {"id": 5, "name": "Closed", "is_closed": True},
            ]})
        if method == "GET" and path.startswith("/projects/"):
            ident = path.split("/")[2].removesuffix(".json")
            project = self.projects.get(ident)
            return Response(200, {"project": project}) if project else Response(404, {})
        if path == "/projects.json":
            project = {"id": self._id(), **json["project"]}
            self.projects[project["identifier"]] = project
            return Response(201, {"project": project})
        if method == "POST" and path.endswith("/versions.json"):
            version = {"id": self._id(), **json["version"]}
            self.versions[version["id"]] = version
            return Response(201, {"version": version})
        if path == "/issues.json":
            issue = {"id": self._id(), **json["issue"]}
            self.issues[issue["id"]] = issue
            return Response(201, {"issue": issue})
        if method == "PUT" and path.startswith("/issues/"):
            self.issues[int(path.split("/")[2].removesuffix(".json"))].update(json["issue"])
            return Response(204)
        if method == "PUT" and path.startswith("/versions/"):
            self.versions[int(path.split("/")[2].removesuffix(".json"))].update(json["version"])
            return Response(204)
        raise AssertionError(f"unexpected {method} {path}")


def test_sync_creates_once_and_then_only_writes_what_changed() -> None:
    fake = FakeRedmine()
    client = rp.RedmineClient("http://redmine.test", "admin-key", session=fake)
    want = rp.desired({"key": "husregel", "name": "Husregel-register"}, pipelines(), [])
    links: dict = {}
    first = rp.sync(client, want, links)
    assert first == {"created": 1 + 1 + 5, "updated": 0, "unchanged": 0}
    project = fake.projects["husregel"]
    assert project["is_public"] is False and project["tracker_ids"] == [1, 2, 3]
    task = fake.issues[links["issues"]["pkg:husregel-M1:T0"]["id"]]
    assert task["tracker_id"] == 2 and task["fixed_version_id"] == links["versions"]["husregel-M1"]["id"]
    assert "Styres af DOR" in task["description"] and task["status_id"] == 1
    requirement = fake.issues[links["issues"]["req:REG-01"]["id"]]
    assert requirement["tracker_id"] == 1 and "fixed_version_id" not in requirement

    writes = len(fake.writes)
    assert rp.sync(client, want, links) == {"created": 0, "updated": 0, "unchanged": 6}
    assert len(fake.writes) == writes

    running = {"milestone_id": "husregel-M1", "status": "running", "packages": {"T0": {"status": "merged"}}}
    want = rp.desired({"key": "husregel", "name": "x"}, pipelines(), [running])
    changed = rp.sync(client, want, links)
    assert changed["updated"] == 2  # T0's status, and the version's description
    assert fake.issues[links["issues"]["pkg:husregel-M1:T0"]["id"]]["status_id"] == 5


def test_an_existing_project_is_adopted_not_duplicated() -> None:
    fake = FakeRedmine()
    fake.projects["husregel"] = {"id": 7, "identifier": "husregel"}
    client = rp.RedmineClient("http://redmine.test", "admin-key", session=fake)
    links: dict = {}
    rp.sync(client, rp.desired({"key": "husregel", "name": "x"}, pipelines(plan=False), []), links)
    assert links["project"] == 7 and not any(w[1] == "/projects.json" for w in fake.writes)


def test_missing_trackers_are_named() -> None:
    client = rp.RedmineClient("http://redmine.test", "admin-key", session=FakeRedmine(trackers=("Bug",)))
    with pytest.raises(rp.RedmineProjectionError, match="«Krav», «Opgave», «Kravændring»"):
        rp.sync(client, rp.desired({"key": "h", "name": "h"}, pipelines(), []), {})


def test_every_project_with_a_factory_is_shown(tmp_path, monkeypatch) -> None:
    from datetime import datetime, timezone

    from domain.actor import Actor, ActorType
    from domain.organization import Organization
    from execution import factories, factory_follow
    from infrastructure.persistence.factory_run_store import FactoryRunNotFound
    from infrastructure.persistence.models import ProjectModel
    from runtime.core import DORRuntime
    from services.runtime_settings import RuntimeSettingsStore

    monkeypatch.setenv("DOR_ENCRYPTION_KEY", "test-root-" + "k" * 40)
    dor = DORRuntime(f"sqlite:///{tmp_path / 'dor.db'}")
    dor.boot()
    dor.create_organization(Organization(id="org-a", name="org-a"))
    dor.register_actor(Actor(id="alice", type=ActorType.HUMAN, identity="alice"), organization_id="org-a")
    dor.register_actor(Actor(id="factory-worker", type=ActorType.SERVICE, identity="factory-worker"), organization_id="org-a")
    now = datetime.now(timezone.utc)
    with dor.database.session("org-a") as session:
        for pid, name in (("uuid-1", "Husregel-register"), ("uuid-2", "Uden fabrik")):
            session.add(ProjectModel(id=pid, organization_id="org-a", name=name, description="", status="draft",
                                     contract_version="1", intent={}, intent_fingerprint="0" * 64,
                                     project_fingerprint="0" * 64, created_by="alice", created_at=now,
                                     updated_at=now, revision=0))
        session.commit()
    settings = RuntimeSettingsStore(dor.database)
    assert rp.project_all(dor, None, "org-a") is None  # Redmine not set up
    settings.put("org-a", rp.SETTING_KEY, {"url": "http://redmine.test", "project_id": "dor"}, updated_by="alice", secret="admin-key")
    factories.assign(settings, "org-a", "uuid-1", "software", known={"software"}, actor="alice", name="Husregel-register")
    monkeypatch.setattr(factory_follow, "organization_pipelines", lambda dor_, org: pipelines())

    class Runs:
        def get_milestone(self, org, milestone_id):
            raise FactoryRunNotFound(milestone_id)

    fake = FakeRedmine()
    result = rp.project_all(dor, Runs(), "org-a", session=fake)
    assert result["ok"] and list(result["projects"]) == ["husregel-register"]
    assert list(fake.projects) == ["husregel-register"]
    stored = settings.get("org-a", rp.LINKS_KEY)["value"]["husregel-register"]
    assert stored["project"] and len(stored["issues"]) == 5
    again = rp.project_all(dor, Runs(), "org-a", session=fake)
    assert again["projects"]["husregel-register"]["created"] == 0

    broken = FakeRedmine(trackers=("Bug",))
    failed = rp.project_all(dor, Runs(), "org-a", session=broken)
    assert not failed["ok"] and "Kravændring" in failed["detail"]


class Requests:
    """An in-memory change-request store with the store's interface."""

    def __init__(self):
        self.rows = {}

    def list(self, org, project_id=None):
        return [r for r in self.rows.values() if project_id is None or r["project_id"] == project_id]

    def create(self, org, project_id, *, title, description, actor, source="dor", external_ref=None):
        for row in self.rows.values():
            if (row["source"], row["external_ref"]) == (source, external_ref):
                return row
        rid = f"CR-{len(self.rows) + 1}"
        self.rows[rid] = {
            "request_id": rid, "project_id": project_id, "title": title, "source": source,
            "external_ref": external_ref, "status": "received", "requirement_version": None,
            "decision_note": None, "reported": None, "requested_by": actor,
        }
        return self.rows[rid]

    def unreported(self, org, source="redmine"):
        return [r for r in self.rows.values() if r["source"] == source and r["reported"] != r["status"]]

    def mark_reported(self, org, rid, status):
        self.rows[rid]["reported"] = status


def test_change_requests_come_in_once_and_their_outcome_goes_back() -> None:
    fake = FakeRedmine()
    open_issues = [{"id": 900, "subject": "Udfasning af regler", "description": "Hvorfor", "author": {"name": "Søren"}}]
    original = fake.request

    def request(method, url, headers=None, json=None, timeout=None):
        if method == "GET" and "/issues.json?" in url:
            assert "tracker_id=3" in url and "status_id=open" in url
            return Response(200, {"issues": open_issues})
        if method == "PUT" and url.endswith("/issues/900.json"):
            fake.writes.append((method, url, json))
            return Response(204)
        return original(method, url, headers, json, timeout)

    fake.request = request
    client = rp.RedmineClient("http://redmine.test", "admin-key", session=fake)
    store = Requests()
    links = {"project": 7}
    first = rp.exchange_change_requests(client, links, store, organization_id="org-a", project_id="uuid-1")
    assert first == {"received": 1, "reported": 1}
    request = store.rows["CR-1"]
    assert (request["title"], request["external_ref"], request["requested_by"]) == ("Udfasning af regler", "900", "redmine:Søren")
    note = fake.writes[-1][2]["issue"]
    assert "CR-1" in note["notes"] and "status_id" not in note

    assert rp.exchange_change_requests(client, links, store, organization_id="org-a", project_id="uuid-1") == {"received": 0, "reported": 0}

    request.update(status="rejected", decision_note="uden for scope")
    rp.exchange_change_requests(client, links, store, organization_id="org-a", project_id="uuid-1")
    closing = fake.writes[-1][2]["issue"]
    assert "afvist" in closing["notes"] and "uden for scope" in closing["notes"] and closing["status_id"] == 5
    assert rp.exchange_change_requests(client, {}, store, organization_id="org-a", project_id="uuid-1") == {"received": 0, "reported": 0}
