"""The factory console's read-only incident and repair chain section."""

from __future__ import annotations

from typing import Any

import pytest
from dashboard.api_client import DORAPIError
from dashboard.incident_chain import (
    acceptance_test_rows,
    diagnosis_rows,
    fetch_diagnoses,
    fetch_diagnosis,
    fetch_execution_receipts,
    fetch_incident,
    fetch_incidents,
    fetch_repair_assignment,
    fetch_repair_assignments,
    incident_rows,
    render_incident_chain,
    repair_assignment_rows,
    transition_rows,
)

_BASE = "/api/v1/factory/organizations/org-a"


class FakeFactoryClient:
    """Records requested paths and serves canned payloads or errors."""

    def __init__(self, payloads, failures=()):
        self.payloads = payloads
        self.failures = failures
        self.calls = []

    def get(self, path, **kwargs):
        self.calls.append((path, kwargs.get("params")))
        if path in self.failures:
            raise DORAPIError(403, "denied", None)
        return self.payloads[path]


class _RecordingSt:
    """Records which blocks were rendered; enough for the contract tests."""

    def __init__(self):
        self.marks: list[tuple[str, str]] = []
        self.dataframes: list[list[dict[str, str]]] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.expanders: list[_RecordingExpander] = []
        self._target: Any = self

    def caption(self, text):
        self.marks.append(("caption", text))

    def subheader(self, text):
        self.marks.append(("subheader", text))

    def dataframe(self, rows, **_):
        self._target.dataframes.append(rows)

    def info(self, text):
        self.infos.append(text)

    def warning(self, text):
        self.warnings.append(text)

    def success(self, text):
        if self._target is self:
            self.marks.append(("success", text))
        else:
            self._target.success(text)

    def expander(self, label):
        expander = _RecordingExpander(self)
        self.expanders.append(expander)
        return expander


class _RecordingExpander:
    """Context-aware like real Streamlit: content goes into the expander."""

    def __init__(self, st: _RecordingSt):
        self._st = st
        self.dataframes: list[list[dict[str, str]]] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.successes: list[str] = []

    def __enter__(self):
        self._st._target = self
        return self

    def __exit__(self, *_):
        self._st._target = self._st
        return False

    def dataframe(self, rows, **_):
        self.dataframes.append(rows)

    def info(self, text):
        self.infos.append(text)

    def warning(self, text):
        self.warnings.append(text)

    def success(self, text):
        self.successes.append(text)


def _client(payloads=None, failures=()):
    return FakeFactoryClient(payloads or {}, failures)


# --------------------------------------------------------------------- #
# Fetching hits the authoritative persisted chain, tenant-scoped
# --------------------------------------------------------------------- #
def test_fetch_incidents_and_assignments_are_milestone_scoped():
    client = _client(
        {
            f"{_BASE}/milestones/M1/incidents": {"incidents": [{"incident_id": "i-1"}]},
            f"{_BASE}/milestones/M1/repair-assignments": {
                "repair_assignments": [{"assignment_id": "a-1"}]
            },
            f"{_BASE}/milestones/M1/execution-receipts": {
                "execution_receipts": [{"receipt_id": "r-1"}]
            },
        }
    )

    assert [i["incident_id"] for i in fetch_incidents(client, "org-a", "M1")] == ["i-1"]
    assert [a["assignment_id"] for a in fetch_repair_assignments(client, "org-a", "M1")] == ["a-1"]
    assert [r["receipt_id"] for r in fetch_execution_receipts(client, "org-a", "M1")] == ["r-1"]
    assert client.calls == [
        (f"{_BASE}/milestones/M1/incidents", None),
        (f"{_BASE}/milestones/M1/repair-assignments", None),
        (f"{_BASE}/milestones/M1/execution-receipts", None),
    ]


def test_fetch_incident_and_diagnoses_and_assignment_detail():
    client = _client(
        {
            f"{_BASE}/incidents/i-1": {"incident_id": "i-1", "transitions": []},
            f"{_BASE}/incidents/i-1/diagnoses": {"diagnoses": []},
            f"{_BASE}/diagnoses/d-1": {"diagnosis_id": "d-1"},
            f"{_BASE}/repair-assignments/a-1": {"assignment_id": "a-1"},
        }
    )

    assert fetch_incident(client, "org-a", "i-1")["incident_id"] == "i-1"
    assert fetch_diagnoses(client, "org-a", "i-1") == []
    assert fetch_diagnosis and fetch_repair_assignment(client, "org-a", "a-1")["assignment_id"] == "a-1"


# --------------------------------------------------------------------- #
# Projections are redacted and fail-closed on unexpected shapes
# --------------------------------------------------------------------- #
def test_incident_rows_fail_closed_on_unexpected_shapes():
    assert incident_rows(None) == []
    rows = incident_rows([None, "garbage"])
    assert [row["Hændelse"] for row in rows] == ["unknown", "unknown"]
    rows = incident_rows([{"incident_id": "i-1", "status": "open", "stage": "test"}])
    assert rows[0]["Status"] == "open"
    assert rows[0]["Kandidat"] == "—"


def test_incident_rows_truncate_candidate_to_short_sha():
    rows = incident_rows([{"incident_id": "i-1", "candidate_commit_sha": "0123456789abcdef"}])
    assert rows[0]["Kandidat"] == "0123456789ab"


def test_transition_rows_keep_the_append_only_order():
    transitions = [
        {"seq": 1, "from_status": "open", "to_status": "acknowledged", "actor": "worker"},
        {"seq": 2, "from_status": "acknowledged", "to_status": "resolved", "actor": "verifier"},
    ]
    rows = transition_rows(transitions)
    assert [row["Seq"] for row in rows] == ["1", "2"]
    assert rows[1]["Til"] == "resolved"
    assert transition_rows([None])[0]["Fra"] == "unknown"


def test_diagnosis_rows_never_show_raw_evidence_content():
    rows = diagnosis_rows(
        [
            {
                "diagnosis_id": "d-1",
                "origin": "failed_tests",
                "action": "rebuild_on_new_base",
                "requires_human": False,
                "evidence": {"raw": "never rendered"},
            }
        ]
    )
    assert rows[0]["Handling"] == "rebuild_on_new_base"
    assert rows[0]["Menneske"] == "nej"
    assert all("raw" not in str(row) for row in rows)


def test_repair_assignment_rows_show_verification_state():
    rows = repair_assignment_rows(
        [
            {
                "assignment_id": "a-1",
                "status": "verified",
                "repair_producer": "codex",
                "verifier_producer": "claude",
                "verified_at": "2026-12-08T12:00:00+00:00",
                "evidence_receipt_id": "r-9",
            }
        ]
    )
    assert rows[0]["Verifikator"] == "claude"
    assert rows[0]["Bevis"] == "r-9"
    assert repair_assignment_rows([None])[0]["Status"] == "unknown"


def test_acceptance_test_rows_show_names_only():
    rows = acceptance_test_rows(
        {"acceptance_tests": [{"name": "test_login_works"}, "test_retry_safe"]}
    )
    assert [row["Test"] for row in rows] == ["test_login_works", "test_retry_safe"]
    assert acceptance_test_rows({}) == []


# --------------------------------------------------------------------- #
# Rendering: read-only and fail-closed
# --------------------------------------------------------------------- #
def test_render_requires_an_organization_and_milestone():
    st = _RecordingSt()
    client = _client()
    render_incident_chain(st, client, "", "")
    assert client.calls == []  # fail-closed: nothing requested, nothing shown
    assert st.warnings


def test_render_reports_unreadable_projections_visibly():
    st = _RecordingSt()
    client = _client(failures={f"{_BASE}/milestones/M1/incidents"})
    render_incident_chain(st, client, "org-a", "M1")
    assert st.warnings and not st.dataframes


def test_render_shows_the_chain_for_one_milestone():
    st = _RecordingSt()
    client = _client(
        {
            f"{_BASE}/milestones/M1/incidents": {
                "incidents": [
                    {
                        "incident_id": "i-1",
                        "status": "acknowledged",
                        "stage": "test",
                        "candidate_commit_sha": "0123456789abcdef",
                        "registered_at": "2026-12-08T12:00:00+00:00",
                    }
                ]
            },
            f"{_BASE}/incidents/i-1": {
                "incident_id": "i-1",
                "transitions": [
                    {"seq": 1, "from_status": "open", "to_status": "acknowledged", "actor": "worker"}
                ],
            },
            f"{_BASE}/incidents/i-1/diagnoses": {
                "diagnoses": [
                    {
                        "diagnosis_id": "d-1",
                        "origin": "failed_tests",
                        "action": "rebuild_on_new_base",
                        "requires_human": False,
                    }
                ]
            },
            f"{_BASE}/milestones/M1/repair-assignments": {
                "repair_assignments": [
                    {
                        "assignment_id": "a-1",
                        "status": "verified",
                        "repair_producer": "codex",
                        "verifier_producer": "claude",
                        "verified_at": "2026-12-08T13:00:00+00:00",
                    }
                ]
            },
            f"{_BASE}/repair-assignments/a-1": {
                "assignment_id": "a-1",
                "status": "verified",
                "verified_at": "2026-12-08T13:00:00+00:00",
                "verified_by": "claude",
                "acceptance_tests": [{"name": "test_login_works"}],
            },
            f"{_BASE}/milestones/M1/execution-receipts": {
                "execution_receipts": [
                    {
                        "receipt_id": "r-1",
                        "recorded_at": "2026-12-08T11:00:00+00:00",
                        "manifest": {
                            "status": "failed",
                            "candidate": {"commit_sha": "0123456789abcdef"},
                        },
                    }
                ]
            },
        }
    )

    render_incident_chain(st, client, "org-a", "M1")

    assert st.warnings == []
    assert st.dataframes[0][0]["Status"] == "acknowledged"  # incidents
    assert st.dataframes[-1][0]["Status"] == "failed"  # receipts read the manifest
    # Drill-down happened inside expanders
    assert any(df and df[0]["Til"] == "acknowledged" for df in st.expanders[0].dataframes)
    assert any(df and df[0]["Test"] == "test_login_works" for df in st.expanders[1].dataframes)
    assert st.expanders[1].successes


def test_factory_run_view_offers_the_incident_chain_tab(monkeypatch):
    """The tab exists in the factory console and is wired to the read model."""
    import inspect

    import dashboard.factory_run_view as view

    source = inspect.getsource(view._render_body)
    assert "Hændelser og reparation" in source
    assert "render_incident_chain" in source
    assert "milestone_id=milestone_id" in inspect.getsource(view.render_factory_run)


if __name__ == "__main__":
    pytest.main([__file__])
