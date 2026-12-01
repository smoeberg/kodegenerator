"""Redmine shows the project; DOR decides (decision 44).

For every DOR project that has a factory, DOR keeps a Redmine project
(created by DOR, identifier = the project's key) and shows in it:

* the requirements, as issues in the requirements tracker;
* the milestones, as Redmine versions;
* the work packages, as issues in the task tracker, under their milestone's
  version, with their status from the milestone state.

Redmine is a view. DOR overwrites what it owns when its own copy changes; an
edit made in Redmine to those issues is not read back. The one way in is the
change-request tracker, which DOR reads separately.

What DOR has created is remembered per organization in the runtime setting
``redmine.projection``, with a fingerprint per item, so an unchanged item is
not written again.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import requests

LINKS_KEY = "redmine.projection"
TIMEOUT = (3.05, 15.0)
DEFAULT_TRACKERS = {"requirement": "Krav", "task": "Opgave", "change": "Kravændring"}
FOOTER = (
    "\n\n---\n_Styres af DOR. Ændringer her overskrives. Kravændringer oprettes som "
    "sag i trackeren «{change}»._"
)
# DOR's package and milestone statuses, in three Redmine states.
DONE = {"merged", "approved", "cancelled", "discarded"}
WORKING = {"running", "started", "rework", "rebuild", "stale", "integrating", "awaiting_review", "finishing"}


class RedmineProjectionError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(item: Mapping[str, Any]) -> str:
    encoded = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()[:16]


def identifier(key: str) -> str:
    """A Redmine project identifier: lower case, starts with a letter, at most 100."""
    value = re.sub(r"[^a-z0-9_-]+", "-", str(key).lower()).strip("-")
    if not value or not value[0].isalpha():
        value = f"p-{value}"
    return value[:100]


def _state(status: str | None) -> str:
    status = str(status or "")
    if status in DONE:
        return "done"
    if status in WORKING:
        return "working"
    return "open"


def _short(text: Any, limit: int = 90) -> str:
    one_line = " ".join(str(text or "").split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def desired(
    project: Mapping[str, Any],
    pipelines: list[Mapping[str, Any]],
    milestones: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """What Redmine should show for one project; pure, from DOR's own state.

    ``pipelines`` are the project's pipelines (with their context), newest
    last; ``milestones`` are the project's milestone states.
    """
    latest = pipelines[-1]["context"] if pipelines else {}
    spec = latest.get("requirements") or {}
    plans = [p["context"].get("work_plan") for p in pipelines if p["context"].get("work_plan")]
    states = {m["milestone_id"]: m for m in milestones}
    done_requirements: set[str] = set()
    versions: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}
    for plan in plans:
        milestone = str(plan["milestone_id"])
        state = states.get(milestone) or {}
        packages = state.get("packages") or {}
        versions[milestone] = {
            "name": milestone,
            "state": "done" if state.get("status") == "merged" else "open",
            "description": _short(
                f"Status i DOR: {state.get('status') or 'ikke startet'}; "
                f"{len(plan.get('packages') or [])} arbejdspakker",
                250,
            ),
        }
        for package in plan.get("packages") or []:
            task_id = str(package["logical_task_id"])
            status = (packages.get(task_id) or {}).get("status")
            if state.get("status") == "merged" and status == "merged":
                done_requirements.update(package.get("requirement_ids") or [])
            tasks[f"pkg:{milestone}:{task_id}"] = {
                "kind": "task",
                "subject": _short(f"{task_id}: {package.get('description') or ''}"),
                "description": "\n".join(
                    [
                        str(package.get("description") or ""),
                        "",
                        f"* Milestone: {milestone}, sprint {package.get('sprint')}",
                        f"* Status i DOR: {status or 'ikke startet'}",
                        "* Krav: " + (", ".join(package.get("requirement_ids") or []) or "—"),
                        "* Afhænger af: " + (", ".join(package.get("dependency_ids") or []) or "—"),
                    ]
                ),
                "state": _state(status),
                "version": milestone,
            }
    requirements: dict[str, dict[str, Any]] = {}
    for item in [*(spec.get("requirements") or []), *(spec.get("non_functional_requirements") or [])]:
        rid = str(item.get("id") or "")
        if not rid:
            continue
        criteria = item.get("acceptance_criteria") or []
        requirements[f"req:{rid}"] = {
            "kind": "requirement",
            "subject": _short(f"{rid}: {item.get('description') or ''}"),
            "description": str(item.get("description") or "").strip()
            + (
                "\n\nAcceptkriterier:\n" + "\n".join(f"* {c}" for c in criteria)
                if criteria
                else ""
            )
            + f"\n\nKravspec version {spec.get('version') or '—'}",
            "state": "done" if rid in done_requirements else "open",
            "version": None,
        }
    return {
        "identifier": identifier(project["key"]),
        "name": str(project.get("name") or project["key"]),
        "description": _short(spec.get("project_description") or "", 900),
        "versions": versions,
        "issues": {**requirements, **tasks},
    }


class RedmineClient:
    """The few Redmine REST calls the projection needs."""

    def __init__(self, url: str, api_key: str, *, session: Any = None) -> None:
        self._url = url.rstrip("/")
        self._headers = {"X-Redmine-API-Key": api_key, "Content-Type": "application/json"}
        self._http = session or requests

    def _call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        response = self._http.request(
            method, f"{self._url}{path}", headers=self._headers, json=body, timeout=TIMEOUT
        )
        if response.status_code in {401, 403}:
            raise RedmineProjectionError(
                f"Redmine afviste nøglen ({response.status_code}); den skal tilhøre en administrator"
            )
        if response.status_code == 422:
            errors = "; ".join((response.json() or {}).get("errors") or [])
            raise RedmineProjectionError(f"Redmine afviste {method} {path}: {errors}")
        try:
            data = response.json() if response.content else None
        except ValueError:
            data = None
        return response.status_code, data

    def get(self, path: str) -> tuple[int, Any]:
        return self._call("GET", path)

    def post(self, path: str, body: Mapping[str, Any]) -> Any:
        status, data = self._call("POST", path, body)
        if status not in {200, 201}:
            raise RedmineProjectionError(f"Redmine svarede {status} på POST {path}")
        return data

    def put(self, path: str, body: Mapping[str, Any]) -> None:
        status, _ = self._call("PUT", path, body)
        if status not in {200, 204}:
            raise RedmineProjectionError(f"Redmine svarede {status} på PUT {path}")


def _trackers(client: RedmineClient, names: Mapping[str, str]) -> dict[str, int]:
    _, data = client.get("/trackers.json")
    by_name = {t["name"].lower(): t["id"] for t in (data or {}).get("trackers") or []}
    missing = [n for n in names.values() if n.lower() not in by_name]
    if missing:
        raise RedmineProjectionError(
            "Redmine mangler trackerne " + ", ".join(f"«{m}»" for m in missing)
            + "; opret dem under Administration → Trackere i Redmine"
        )
    return {kind: by_name[name.lower()] for kind, name in names.items()}


def _statuses(client: RedmineClient) -> dict[str, int | None]:
    _, data = client.get("/issue_statuses.json")
    statuses = (data or {}).get("issue_statuses") or []
    working = next(
        (s["id"] for s in statuses if re.search(r"progress|gang|arbejd", s["name"], re.I)), None
    )
    done = next((s["id"] for s in statuses if s.get("is_closed")), None)
    opened = next((s["id"] for s in statuses if not s.get("is_closed")), None)
    return {"open": opened, "working": working or opened, "done": done}


def sync(
    client: RedmineClient,
    want: Mapping[str, Any],
    links: dict[str, Any],
    *,
    trackers: Mapping[str, str] = DEFAULT_TRACKERS,
) -> dict[str, Any]:
    """Bring one Redmine project in line with ``want``; ``links`` is updated in place.

    Returns {"created": n, "updated": n, "unchanged": n}.
    """
    ids = _trackers(client, trackers)
    statuses = _statuses(client)
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    footer = FOOTER.format(change=trackers["change"])

    project_id = links.get("project")
    if project_id is None:
        status, data = client.get(f"/projects/{want['identifier']}.json")
        if status == 200:
            project_id = data["project"]["id"]
        else:
            created = client.post(
                "/projects.json",
                {
                    "project": {
                        "name": want["name"],
                        "identifier": want["identifier"],
                        "description": want["description"] + footer,
                        "is_public": False,
                        "tracker_ids": sorted(ids.values()),
                        "enabled_module_names": ["issue_tracking", "roadmap"],
                    }
                },
            )
            project_id = created["project"]["id"]
            counts["created"] += 1
        links["project"] = project_id
        links["identifier"] = want["identifier"]

    versions = links.setdefault("versions", {})
    for milestone, version in want["versions"].items():
        body = {
            "version": {
                "name": version["name"],
                "status": "closed" if version["state"] == "done" else "open",
                "description": version["description"],
            }
        }
        fingerprint = _fingerprint(body)
        known = versions.get(milestone)
        if known is None:
            created = client.post(f"/projects/{project_id}/versions.json", body)
            versions[milestone] = {"id": created["version"]["id"], "fp": fingerprint}
            counts["created"] += 1
        elif known["fp"] != fingerprint:
            client.put(f"/versions/{known['id']}.json", body)
            known["fp"] = fingerprint
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1

    issues = links.setdefault("issues", {})
    for key, item in want["issues"].items():
        body: dict[str, Any] = {
            "subject": item["subject"],
            "description": item["description"] + footer,
            "tracker_id": ids["requirement" if item["kind"] == "requirement" else "task"],
        }
        status_id = statuses.get(item["state"])
        if status_id is not None:
            body["status_id"] = status_id
        if item.get("version") in versions:
            body["fixed_version_id"] = versions[item["version"]]["id"]
        fingerprint = _fingerprint(body)
        known = issues.get(key)
        if known is None:
            created = client.post(
                "/issues.json", {"issue": {"project_id": project_id, **body}}
            )
            issues[key] = {"id": created["issue"]["id"], "fp": fingerprint}
            counts["created"] += 1
        elif known["fp"] != fingerprint:
            client.put(f"/issues/{known['id']}.json", {"issue": body})
            known["fp"] = fingerprint
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    links["synced_at"] = _now()
    return counts


REPORTS = {
    "received": "Modtaget i DOR som {id}. Styregruppen beslutter i DOR; status skrives her.",
    "in_version": "{id} er taget ind i kravversion {version}, som nu udarbejdes i DOR.",
    "approved": "{id} er indarbejdet i kravversion {version}, som er projektets nye baseline.",
    "rejected": "{id} er afvist i DOR: {note}",
}


def exchange_change_requests(
    client: RedmineClient,
    links: Mapping[str, Any],
    store: Any,
    *,
    organization_id: str,
    project_id: str,
    trackers: Mapping[str, str] = DEFAULT_TRACKERS,
) -> dict[str, int]:
    """The one way in from Redmine: change requests (decision 44).

    Open issues in the change-request tracker of the project's Redmine
    project are received in DOR once each; DOR then tells each issue what
    became of it, and closes it when the board has settled it.
    """
    if not links.get("project"):
        return {"received": 0, "reported": 0}
    ids = _trackers(client, trackers)
    statuses = _statuses(client)
    status, data = client.get(
        f"/issues.json?project_id={links['project']}&tracker_id={ids['change']}"
        "&status_id=open&limit=100&sort=id"
    )
    received = 0
    for issue in (data or {}).get("issues") or [] if status == 200 else []:
        before = store.list(organization_id, project_id)
        created = store.create(
            organization_id,
            project_id,
            title=issue.get("subject") or f"Redmine #{issue['id']}",
            description=issue.get("description") or "",
            actor=f"redmine:{(issue.get('author') or {}).get('name') or 'ukendt'}",
            source="redmine",
            external_ref=str(issue["id"]),
        )
        received += created["request_id"] not in {r["request_id"] for r in before}
    reported = 0
    for request in store.unreported(organization_id, "redmine"):
        if request["project_id"] != project_id:
            continue
        body: dict[str, Any] = {
            "notes": REPORTS[request["status"]].format(
                id=request["request_id"],
                version=request.get("requirement_version"),
                note=request.get("decision_note") or "",
            )
        }
        if request["status"] in ("approved", "rejected") and statuses.get("done"):
            body["status_id"] = statuses["done"]
        client.put(f"/issues/{request['external_ref']}.json", {"issue": body})
        store.mark_reported(organization_id, request["request_id"], request["status"])
        reported += 1
    return {"received": received, "reported": reported}


SETTING_KEY = "integration.redmine"


def load_config(database: Any, organization_id: str) -> dict[str, Any] | None:
    """URL, key and tracker names from Administration → Redmine; None if not set up."""
    from services.runtime_settings import RuntimeSettingsStore

    store = RuntimeSettingsStore(database)
    row = store.get(organization_id, SETTING_KEY)
    if not row:
        return None
    value = row.get("value") or {}
    key = store.secret(organization_id, SETTING_KEY)
    if not (value.get("url") and key):
        return None
    trackers = {**DEFAULT_TRACKERS, **{k: v for k, v in (value.get("trackers") or {}).items() if v}}
    return {"url": str(value["url"]), "api_key": key, "trackers": trackers}


def project_all(
    dor: Any,
    run_store: Any,
    organization_id: str,
    *,
    session: Any = None,
    change_requests: Any = None,
) -> dict[str, Any] | None:
    """Show every DOR project with a factory in Redmine; None if Redmine is not set up.

    A failure in one project is reported and does not stop the others.
    """
    from sqlalchemy import select

    from execution.factories import project_factories, project_keys
    from execution.factory_follow import organization_pipelines
    from infrastructure.persistence.factory_run_store import FactoryRunNotFound
    from infrastructure.persistence.models import ProjectModel
    from services.runtime_settings import RuntimeSettingsStore

    config = load_config(dor.database, organization_id)
    if config is None:
        return None
    settings = RuntimeSettingsStore(dor.database)
    keys = project_keys(settings, organization_id)
    factories = project_factories(settings, organization_id)
    with dor.database.session(organization_id) as db:
        names = dict(
            db.execute(
                select(ProjectModel.id, ProjectModel.name).where(
                    ProjectModel.organization_id == organization_id
                )
            ).all()
        )
    pipelines = sorted(
        organization_pipelines(dor, organization_id), key=lambda p: p["updated_at"]
    )
    row = settings.get(organization_id, LINKS_KEY)
    all_links = dict((row or {}).get("value") or {})
    client = RedmineClient(config["url"], config["api_key"], session=session)
    result: dict[str, Any] = {"ok": True, "projects": {}, "detail": "", "at": _now()}
    problems = []
    for project_id, key in sorted(keys.items()):
        if project_id not in names or not factories.get(project_id):
            continue
        own = [p for p in pipelines if p["context"].get("project_id") == project_id]
        milestones = []
        for pipeline in own:
            plan = pipeline["context"].get("work_plan") or {}
            if plan.get("milestone_id"):
                try:
                    milestones.append(
                        run_store.get_milestone(organization_id, str(plan["milestone_id"]))
                    )
                except FactoryRunNotFound:
                    pass  # planned, not started
        want = desired({"key": key, "name": names[project_id]}, own, milestones)
        links = dict(all_links.get(key) or {})
        try:
            counts = sync(client, want, links, trackers=config["trackers"])
            if change_requests is not None:
                counts.update(
                    exchange_change_requests(
                        client,
                        links,
                        change_requests,
                        organization_id=organization_id,
                        project_id=project_id,
                        trackers=config["trackers"],
                    )
                )
            result["projects"][key] = counts
        except (RedmineProjectionError, requests.RequestException) as exc:
            problems.append(f"{key}: {exc}")
        all_links[key] = links  # what was created before a failure is kept
    settings.put(organization_id, LINKS_KEY, all_links, updated_by="factory-worker")
    if problems:
        result.update(ok=False, detail="; ".join(problems)[:1500])
    return result
