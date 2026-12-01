from dashboard.command_center import incident_table_rows, summarize_executions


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


def test_empty_source_is_a_verified_zero():
    assert summarize_executions([]) == {
        "workflows": 0, "active": 0, "attention": 0, "failed": 0, "open_tasks": 0,
    }


def test_unavailable_source_is_unknown_not_zero():
    assert summarize_executions(None) == {
        "workflows": None,
        "active": None,
        "attention": None,
        "failed": None,
        "open_tasks": None,
    }


def test_missing_fields_do_not_become_zero_or_healthy_counts():
    summary = summarize_executions([{"workflow_id": "w-1", "current_state": None}])
    assert summary == {
        "workflows": 1,
        "active": None,
        "attention": None,
        "failed": None,
        "open_tasks": None,
    }


def test_negative_and_malformed_task_counts_are_unknown():
    rows = [
        {"current_state": "running", "action_required": "none", "task_open": -1},
        {"current_state": "released", "action_required": "none", "task_open": "?"}
    ]
    assert summarize_executions(rows)["open_tasks"] is None


def test_incident_table_exposes_candidate_and_execution_provenance():
    rows = incident_table_rows([
        {
            "incident_id": "incident-1",
            "status": "detected",
            "severity": "error",
            "milestone_id": "milestone-1",
            "execution_id": "execution-1",
            "candidate_commit_sha": "a" * 40,
            "created_at": "2026-12-01T10:00:00+00:00",
            "receipt_manifest_sha256": "b" * 64,
            "manifest": {"private": "must not be rendered"},
        }
    ])
    assert rows == [{
        "Incident": "incident-1",
        "Status": "detected",
        "Alvor": "error",
        "Milestone": "milestone-1",
        "Execution": "execution-1",
        "Kandidat": "a" * 12,
        "Oprettet": "2026-12-01T10:00:00+00:00",
    }]
