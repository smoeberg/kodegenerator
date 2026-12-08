from dashboard.api_client import DORAPIError
from dashboard.command_center import (
    FACTORY_MILESTONE_LIMIT,
    factory_assignment_rows,
    factory_incident_rows,
    fetch_factory_ops,
    summarize_executions,
    summarize_factory_ops,
)


def test_summary_counts_only_canonical_execution_rows():
    rows = [
        {"workflow_id": "w-1", "current_state": "running",
         "action_required": "work_in_progress", "task_open": 3},
        {"workflow_id": "w-2", "current_state": "waiting",
         "action_required": "human_decision", "task_open": 1},
        {"workflow_id": "w-3", "current_state": "failed",
         "action_required": "terminal", "task_open": 0},
        {"workflow_id": "w-4", "current_state": "released",
         "action_required": "terminal", "task_open": 0},
        None,
    ]
    assert summarize_executions(rows) == {
        "workflows": 4,
        "active": 2,
        "attention": 1,
        "failed": 1,
        "open_tasks": 4,
    }


def test_summary_handles_empty_and_unknown_states():
    assert summarize_executions([]) == {
        "workflows": 0, "active": 0, "attention": 0, "failed": 0, "open_tasks": 0,
    }
    assert summarize_executions([{"current_state": None}])["active"] == 1

def test_factory_ops_summary_counts_known_statuses_and_unknowns():
    incidents = [
        {"incident_id": "i-1", "status": "open"},
        {"incident_id": "i-2", "status": "acknowledged"},
        {"incident_id": "i-3", "status": "resolved"},
        {"incident_id": "i-4", "status": "weird"},
        None,
    ]
    assignments = [
        {"assignment_id": "a-1", "status": "open"},
        {
            "assignment_id": "a-2",
            "status": "verified",
            "evidence_receipt_id": "receipt-1",
        },
        {"assignment_id": "a-3", "status": "verified"},  # no evidence
        {"assignment_id": "a-4", "status": None},
    ]
    counts = summarize_factory_ops(incidents, assignments)
    assert counts["incidents_open"] == 1
    assert counts["incidents_acknowledged"] == 1
    assert counts["incidents_resolved"] == 1
    assert counts["assignments_open"] == 1
    assert counts["assignments_verified"] == 2
    assert counts["verified_with_evidence"] == 1
    assert counts["incidents_unknown"] == 2
    assert counts["assignments_unknown"] == 1


def test_factory_ops_summary_is_empty_for_no_rows():
    counts = summarize_factory_ops([], [])
    assert counts["incidents"] == 0 and counts["assignments"] == 0
    assert counts["incidents_open"] == 0 and counts["assignments_open"] == 0


def test_incident_and_assignment_rows_are_newest_first_and_explicit():
    rows = factory_incident_rows(
        [
            {"incident_id": "i-1", "registered_at": "2026-12-01T10:00:00+00:00",
             "milestone_id": "M1", "stage": "tests", "status": "open",
             "summary": "tests failed"},
            {"incident_id": "i-2", "registered_at": "2026-12-02T10:00:00+00:00",
             "milestone_id": "M1", "stage": "tests", "status": "open",
             "summary": "also failed"},
            {"no_registered_at": True},
        ]
    )
    assert [row["Incident"] for row in rows] == ["i-2", "i-1"]
    assert all(row["Resume"] for row in rows)

    rows = factory_assignment_rows(
        [{"assignment_id": "a-1", "created_at": "2026-12-03T10:00:00+00:00"}]
    )
    assert rows[0]["Reparatør"] == "—"  # missing values are explicit, never blank
    assert factory_assignment_rows([{"no_created_at": True}]) == []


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


def test_fetch_factory_ops_reads_incidents_and_assignments_per_milestone():
    client = FakeFactoryClient(
        {
            "/api/v1/factory/organizations/org-a/milestones": {
                "milestones": [
                    {"milestone_id": "M1", "updated_at": "2026-12-02"},
                    {"milestone_id": "M2", "updated_at": "2026-12-01"},
                ]
            },
            "/api/v1/factory/organizations/org-a/milestones/M1/incidents": {
                "incidents": [{"incident_id": "i-1", "status": "open"}]
            },
            "/api/v1/factory/organizations/org-a/milestones/M1/repair-assignments": {
                "repair_assignments": [
                    {"assignment_id": "a-1", "status": "verified"}
                ]
            },
            "/api/v1/factory/organizations/org-a/milestones/M2/incidents": {
                "incidents": []
            },
            "/api/v1/factory/organizations/org-a/milestones/M2/repair-assignments": {
                "repair_assignments": []
            },
        }
    )
    incidents, assignments, errors = fetch_factory_ops(client, "org-a")
    assert errors == []
    assert [i["incident_id"] for i in incidents] == ["i-1"]
    assert [a["assignment_id"] for a in assignments] == ["a-1"]
    assert all(params == {"limit": 100} for _, params in client.calls[1:])


def test_fetch_factory_ops_caps_milestones_and_reports_failures_visibly():
    # M1 is the newest milestone (desc sort), so the cap keeps it.
    payloads = {
        "/api/v1/factory/organizations/org-a/milestones": {
            "milestones": [
                {"milestone_id": f"M{n}", "updated_at": f"2026-12-{13 - n:02d}"}
                for n in range(1, FACTORY_MILESTONE_LIMIT + 3)
            ]
        }
    }
    for n in range(1, FACTORY_MILESTONE_LIMIT + 1):
        payloads[f"/api/v1/factory/organizations/org-a/milestones/M{n}/incidents"] = {
            "incidents": []
        }
        payloads[
            f"/api/v1/factory/organizations/org-a/milestones/M{n}/repair-assignments"
        ] = {"repair_assignments": []}
    client = FakeFactoryClient(payloads, failures={
        "/api/v1/factory/organizations/org-a/milestones/M1/incidents",
    })
    incidents, assignments, errors = fetch_factory_ops(client, "org-a")
    # Only the newest 10 milestones are inspected.
    assert len(client.calls) == 1 + FACTORY_MILESTONE_LIMIT * 2
    # The unreadable milestone is an explicit error, never silent or green.
    assert errors == ["incidenter for M1 kunne ikke hentes (HTTP 403)."]
    assert incidents == [] and assignments == []
