"""The human approval surface's read-only decision detail drilldown."""

from __future__ import annotations

from typing import Any

from dashboard.api_client import DORAPIError
from dashboard.decision_detail import (
    agent_vote_rows,
    decision_alternative_rows,
    decision_detail_rows,
    fetch_decision,
    render_decision_detail,
)


class FakeDecisionClient:
    """Records requested paths and serves canned payloads or errors."""

    def __init__(self, payloads, failures=()):
        self.payloads = payloads
        self.failures = failures
        self.calls: list[str] = []

    def get(self, path, **kwargs):
        self.calls.append(path)
        if path in self.failures:
            raise DORAPIError(403, "denied", None)
        return self.payloads.get(path)


class _RecordingExpander:
    def __init__(self, st: _RecordingSt) -> None:
        self._st = st
        st.dataframes_target = self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._st.dataframes_target = self._st
        return False

    def dataframe(self, rows, **kwargs):
        self._st.dataframes.append(("expander", rows))

    def caption(self, text):
        self._st.marks.append(("caption", text))


class _RecordingSt:
    """Records which blocks were rendered; enough for the contract tests."""

    def __init__(self):
        self.marks: list[tuple[str, str]] = []
        self.dataframes: list[tuple[str, list[dict[str, str]]]] = []
        self.warnings: list[str] = []
        self.dataframes_target: Any = self

    def caption(self, text):
        self.marks.append(("caption", text))

    def warning(self, text):
        self.warnings.append(text)

    def dataframe(self, rows, **kwargs):
        self.dataframes.append(("body", rows))

    def expander(self, label):
        self.marks.append(("expander", label))
        return _RecordingExpander(self)


_DECISION = {
    "decision_id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0",
    "project_id": "case-42",
    "category": "ARCHITECTURE",
    "question": "Skal betalingsservice isoleres i eget modul?",
    "status": "HUMAN_REQUIRED",
    "risk_level": "HIGH",
    "provenance_id": "prov-998877665544",
    "created_at": "2026-12-14T08:00:00+00:00",
    "resolved_at": None,
    "alternatives": [
        {
            "key": "MODUL",
            "title": "Eget modul",
            "risk_level": "LOW",
            "pros": ["isoleret", "testbar"],
            "cons": ["mere opsætning"],
            "risks": ["komplexitet"],
        },
        "not-a-mapping",
    ],
    "agent_votes": [
        {
            "agent_id": "agent-777-8888-9999",
            "selected_alternative": "MODUL",
            "confidence": 0.87,
            "provenance_id": "prov-abc123456789",
            "argument": "intern analyse der ikke må vises",
        },
        "not-a-mapping",
    ],
}


def test_fetch_decision_hits_the_canonical_detail_endpoint():
    client = FakeDecisionClient({})
    fetch_decision(client, "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")
    assert client.calls == ["/api/v1/decisions/0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"]


def test_detail_rows_are_allow_listed_and_fail_closed():
    rows = decision_detail_rows(_DECISION)
    labels = [row["felt"] for row in rows]
    assert labels[0] == "Beslutnings-id"
    assert "Sporgsmal" in labels
    by_label = {row["felt"]: row["vaerdi"] for row in rows}
    # Identifiers are truncated, never the full stored value.
    assert by_label["Beslutnings-id"] == "0f1e2d3c-4b5"
    assert by_label["Proveniens"] == "prov-9988776"
    assert by_label["Sporgsmal"] == "Skal betalingsservice isoleres i eget modul?"
    # Missing fields surface as unknown, never as guessed values.
    sparse = decision_detail_rows({"decision_id": ""})
    assert all(row["vaerdi"] == "unknown" for row in sparse)


def test_alternative_rows_count_rather_than_dump_the_arguments():
    rows = decision_alternative_rows(_DECISION)
    assert rows == [
        {
            "noegle": "MODUL",
            "titel": "Eget modul",
            "risiko": "LOW",
            "for": "2",
            "imod": "1",
            "risici": "1",
        }
    ]
    assert decision_alternative_rows({"alternatives": "oops"}) == []


def test_agent_vote_rows_redact_the_argument_text():
    rows = agent_vote_rows(_DECISION)
    assert rows == [
        {
            "agent": "agent-777-88",
            "stemme": "MODUL",
            "selvtillid": "0.87",
            "proveniens": "prov-abc1234",
        }
    ]
    flattened = str(rows)
    assert "intern analyse" not in flattened
    assert agent_vote_rows({"agent_votes": None}) == []


def test_render_renders_the_record_as_the_expander_body():
    client = FakeDecisionClient(
        {"/api/v1/decisions/dec-1": _DECISION}
    )
    st = _RecordingSt()
    render_decision_detail(st, client, "dec-1")
    assert [path for path in client.calls] == ["/api/v1/decisions/dec-1"]
    # The expander itself is created by the inbox; the body renders the rows.
    assert [kind for kind, _ in st.dataframes] == ["body", "body", "body"]
    assert any("Alternativer" in text for _, text in st.marks)
    assert any("Agentstemmer" in text for _, text in st.marks)
    assert st.warnings == []


def test_render_surfaces_api_failure_as_unknown_not_green(monkeypatch):
    client = FakeDecisionClient({}, failures={"/api/v1/decisions/dec-1"})
    recorded = {}

    def fake_render_api_error(exc, *, key, operation):
        recorded["key"] = key
        recorded["operation"] = operation

    monkeypatch.setattr(
        "dashboard.decision_detail.render_api_error", fake_render_api_error
    )
    st = _RecordingSt()
    render_decision_detail(st, client, "dec-1")
    assert st.dataframes == [] and st.warnings == []
    assert recorded["key"] == "decision-detail-error-dec-1"
    assert "Beslutningsrekorden" in recorded["operation"]


def test_render_surfaces_an_invalid_payload_as_unknown_not_green():
    client = FakeDecisionClient({"/api/v1/decisions/dec-1": ["not", "a", "mapping"]})
    st = _RecordingSt()
    render_decision_detail(st, client, "dec-1")
    assert st.dataframes == []
    assert st.warnings == ["Beslutningsrekorden er ukendt (ugyldigt svar) - ikke gron."]


def test_case_clarification_wires_the_detail_drilldown_into_the_inbox():
    source = __import__("pathlib").Path("dashboard/case_clarification.py").read_text(
        encoding="utf-8"
    )
    assert "from dashboard.decision_detail import render_decision_detail" in source
    assert "render_decision_detail(st, client, decision_id)" in source
    # The GUI still never creates decisions - that belongs to the backend.
    assert "create_decision" not in source


def test_render_api_error_import_matches_the_case_surface_convention():
    # The drilldown shares the case surface's error rendering, so failures
    # look the same in the inbox as everywhere else.
    import inspect

    from dashboard import decision_detail

    src = inspect.getsource(decision_detail)
    assert "from dashboard.user_feedback import render_api_error" in src
