"""Administration → Fabriksopsætning: keys and roles are set up in the web app."""

from __future__ import annotations

from dashboard.factory_setup_view import ClientApi, apply, readiness, role_rows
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
    }
    assert all(line["klar"] for line in readiness(done))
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
