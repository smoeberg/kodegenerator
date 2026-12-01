"""Administration → Fabriksopsætning: keys and roles are set up in the web app."""

from __future__ import annotations

from datetime import datetime, timezone

from dashboard.factory_setup_view import (
    ClientApi,
    apply,
    readiness,
    role_rows,
    worker_line,
)
from tests.execution.test_first_run import FakeApi

SETUP = {
    "encryption_ready": True,
    "applied": None,
    "connections": [
        {
            "connection_id": "anthropic-api",
            "brand": "anthropic",
            "endpoint": "a",
            "credential_configured": True,
        },
        {
            "connection_id": "openai-api",
            "brand": "openai",
            "endpoint": "o",
            "credential_configured": False,
        },
        {
            "connection_id": "mistral-api",
            "brand": "mistral",
            "endpoint": "m",
            "credential_configured": False,
        },
    ],
    "roles": [
        {
            "role": "code_auditor",
            "bot_profile_id": "fr-code-auditor",
            "deployment_id": "mistral-large",
            "brand": "mistral",
        }
    ],
    "agents": {
        "coder": {"agent": "codex", "brand": "openai", "connection_id": "openai-api"}
    },
}


def test_the_checklist_says_what_is_missing() -> None:
    lines = {line["punkt"]: line for line in readiness(SETUP)}
    assert lines["Kryptering af nøgler"]["klar"] is True
    assert not lines["Nøgler til producenterne"]["klar"]
    assert (
        lines["Nøgler til producenterne"]["hvad"] == "Indtast nøgle for OpenAI, Mistral"
    )
    assert not lines["Rollefordeling anvendt"]["klar"]
    done = {
        **SETUP,
        "connections": [
            {**c, "credential_configured": True} for c in SETUP["connections"]
        ],
        "applied": {
            "roles": {"code_auditor": "fr-code-auditor"},
            "agents": {"coder": {}},
        },
        "worker": {
            "status": "ready",
            "heartbeat_at": "2026-12-01T10:00:00+00:00",
            "forgejo": {"ok": True, "repository": "fabrik/husregel-register"},
            "redmine": {"ok": True, "projects": ["husregel-register"]},
        },
        "forgejo": {"configured": True},
        "redmine": {"configured": True},
    }
    now = datetime(2026, 12, 1, 10, 1, tzinfo=timezone.utc)
    assert all(line["klar"] for line in readiness(done, now=now))
    rows = {r["rolle"]: r for r in role_rows(done)}
    assert (
        rows["Kodeauditør"]["producent"] == "Mistral"
        and rows["Kodeauditør"]["anvendt"] == "✅"
    )
    assert rows["Kodere"]["model"] == "codex"


class GuiClient:
    """The GUI's API client over the stateful fake API of the first-run tests."""

    def __init__(self) -> None:
        self.api = FakeApi()
        self.recorded = None

    def _call(self, method, path, json=None):
        from dashboard.api_client import DORAPIError

        if path.endswith("/setup") and method == "PUT":
            self.recorded = json
            return {"applied_by": "alice"}
        status, body = self.api.call(method, path, json)
        if status >= 400:
            raise DORAPIError(status, f"HTTP {status}")
        return body

    def get(self, path, **kw):
        return self._call("GET", path)

    def post(self, path, json=None, **kw):
        return self._call("POST", path, json)

    def put(self, path, json=None, **kw):
        return self._call("PUT", path, json)


def test_applying_creates_the_catalog_stores_typed_keys_and_records_it() -> None:
    client = GuiClient()
    log, record = apply(
        client,
        "org-1",
        {"anthropic-api": "KEY-A", "openai-api": "KEY-O", "mistral-api": "KEY-M"},
    )
    assert client.api.keys == {
        "anthropic-api": "KEY-A",
        "openai-api": "KEY-O",
        "mistral-api": "KEY-M",
    }
    assert sum(1 for line in log if line.startswith("activated profile")) == 10
    assert client.recorded == {"catalog_log": log}
    assert record == {"applied_by": "alice"}
    assert "KEY-" not in " ".join(log)


def test_the_gui_client_reports_api_errors_as_statuses() -> None:
    client = GuiClient()
    assert ClientApi(client, "org-1").call("GET", "/nowhere")[0] == 404


def test_the_worker_line_tells_why_it_cannot_work() -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    assert "ikke meldt sig" in worker_line(None, now=now)["hvad"]
    stale = {"status": "ready", "heartbeat_at": "2026-12-01T09:50:00+00:00"}
    assert (
        worker_line(stale, now=now)["hvad"] == "Arbejderen har ikke meldt sig i 10 min."
    )
    broken = {
        "status": "sandbox_failed",
        "heartbeat_at": "2026-12-01T10:00:00+00:00",
        "sandbox": {"detail": "bwrap: No permissions to create new namespace"},
    }
    line = worker_line(broken, now=now)
    assert not line["klar"] and "namespace" in line["hvad"]
    working = {
        "status": "working",
        "command": "run_sprint",
        "heartbeat_at": "2026-12-01T10:00:00+00:00",
    }
    assert worker_line(working, now=now) == {
        "punkt": "Fabrikkens arbejder",
        "klar": True,
        "hvad": "arbejder på run_sprint",
    }


def test_the_checklist_says_where_the_code_is_stored() -> None:
    from dashboard.factory_setup_view import forgejo_line

    assert not forgejo_line(None, None)["klar"]
    assert "Administration → Forgejo" in forgejo_line({"configured": False}, {})["hvad"]
    waiting = forgejo_line({"configured": True}, {"status": "ready"})
    assert not waiting["klar"] and "endnu ikke" in waiting["hvad"]
    failed = forgejo_line(
        {"configured": True},
        {"forgejo": {"ok": False, "detail": "", "rejected": ["refs/heads/main"]}},
    )
    assert not failed["klar"] and "refs/heads/main" in failed["hvad"]
    ok = forgejo_line({"configured": True}, {"forgejo": {"ok": True, "repository": "fabrik/p"}})
    assert ok["klar"] and "fabrik/p" in ok["hvad"]


def test_the_checklist_says_whether_redmine_shows_the_projects() -> None:
    from dashboard.factory_setup_view import redmine_line

    assert "Administration → Redmine" in redmine_line(None, None)["hvad"]
    assert "endnu ikke" in redmine_line({"configured": True}, {})["hvad"]
    failed = redmine_line({"configured": True}, {"redmine": {"ok": False, "detail": "mangler «Krav»"}})
    assert not failed["klar"] and "«Krav»" in failed["hvad"]
    empty = redmine_line({"configured": True}, {"redmine": {"ok": True, "projects": []}})
    assert empty["klar"] and "intet projekt" in empty["hvad"]
