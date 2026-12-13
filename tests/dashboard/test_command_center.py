from dashboard.api_client import DORAPIError
from dashboard.command_center import (
    AUTHORITY_ROW_LIMIT,
    CORRELATION_EVENT_LIMIT,
    EVENT_FEED_LIMIT,
    FACTORY_MILESTONE_LIMIT,
    QUEUE_ROW_LIMIT,
    alert_rows,
    audit_search_filters,
    authority_decision_rows,
    authority_grant_rows,
    correlation_agent_log_rows,
    correlation_artifact_rows,
    correlation_certificate_rows,
    correlation_event_rows,
    correlation_job_rows,
    correlation_decision_rows,
    correlation_queue_rows,
    correlation_receipt_rows,
    correlation_task_budget_rows,
    correlation_task_dod_rows,
    correlation_timeline_rows,
    evidence_workflow_candidates,
    select_evidence_workflow,
    event_feed_rows,
    event_trend_rows,
    execution_state_options,
    factory_assignment_rows,
    factory_incident_rows,
    fetch_alerts,
    fetch_authority,
    fetch_correlation,
    fetch_event_feed,
    fetch_factory_ops,
    fetch_queue_ops,
    filter_executions,
    llm_call_rows,
    queue_message_rows,
    render_alerts,
    render_authority,
    render_evidence_chain,
    render_event_feed,
    render_queue_ops,
    summarize_alerts,
    summarize_executions,
    summarize_factory_ops,
    summarize_queue_ops,
    unlinked_gap_lines,
    worker_rows,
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


def test_execution_state_options_are_distinct_and_sorted():
    rows = [
        {"current_state": "running"},
        {"current_state": "failed"},
        {"current_state": "running"},
        {"current_state": None},
        None,
    ]

    assert execution_state_options(rows) == ["failed", "running"]
    assert execution_state_options([]) == []
    assert execution_state_options(None) == []


def test_executions_can_be_filtered_by_state():
    rows = [
        {"workflow_id": "w-1", "current_state": "running"},
        {"workflow_id": "w-2", "current_state": "failed"},
        None,
    ]

    assert filter_executions(rows, "failed") == [rows[1]]
    assert filter_executions(rows, "alle") == [rows[0], rows[1]]
    assert filter_executions(rows, None) == [rows[0], rows[1]]
    assert filter_executions(rows, "unknown-state") == []
    assert filter_executions(None, "failed") == []


def test_event_trends_aggregate_per_day_with_failure_signals():
    events = [
        {"event_id": "e-1", "event_type": "WORKFLOW_CREATED",
         "timestamp": "2026-12-08T09:00:00+00:00"},
        {"event_id": "e-2", "event_type": "WORKFLOW_FAILED",
         "timestamp": "2026-12-08T10:00:00+00:00"},
        {"event_id": "e-3", "event_type": "AUTHORIZATION_DENIED",
         "timestamp": "2026-12-08T10:30:00+00:00"},
        {"event_id": "e-4", "event_type": "POLICY_VIOLATED",
         "timestamp": "2026-12-07T08:00:00+00:00"},
        {"event_id": "e-5", "event_type": "TASK_FAILED",
         "timestamp": "not-a-timestamp"},
        None,
    ]

    rows = event_trend_rows(events)

    assert rows == [
        {"Dag": "ukendt", "Hændelser": 1, "Fejlede": 1, "Nægtede": 0,
         "Policybrud": 0},
        {"Dag": "2026-12-08", "Hændelser": 3, "Fejlede": 1, "Nægtede": 1,
         "Policybrud": 0},
        {"Dag": "2026-12-07", "Hændelser": 1, "Fejlede": 0, "Nægtede": 0,
         "Policybrud": 1},
    ]


def test_event_trends_fail_closed_on_unexpected_shapes():
    assert event_trend_rows(None) == []
    assert event_trend_rows("garbage") == []
    assert event_trend_rows([]) == []


def test_fetch_event_feed_sends_only_canonical_audit_filters():
    client = FakeFactoryClient({"/api/v1/execution/feed": {"events": []}})

    fetch_event_feed(
        client,
        "org-a",
        None,
        {
            "event_type": "  AUTHORIZATION_DENIED  ",
            "actor_id": "mallory",
            "since": "",
            "bogus": "x",
            "aggregate_id": 7,
        },
    )

    assert client.calls == [
        (
            "/api/v1/execution/feed",
            {
                "organization_id": "org-a",
                "limit": EVENT_FEED_LIMIT,
                "event_type": "AUTHORIZATION_DENIED",
                "actor_id": "mallory",
            },
        )
    ]


def test_fetch_event_feed_without_filters_keeps_the_existing_contract():
    client = FakeFactoryClient({"/api/v1/execution/feed": {"events": []}})

    fetch_event_feed(client, "org-a")

    assert client.calls == [
        ("/api/v1/execution/feed", {"organization_id": "org-a", "limit": EVENT_FEED_LIMIT})
    ]


def test_audit_search_filters_keep_only_non_empty_strings():
    import streamlit as st

    st.session_state["audit_search_filters"] = {
        "event_type": "  WORKFLOW_FAILED  ",
        "actor_id": 7,
        "since": "",
        "bogus": "x",
    }
    try:
        assert audit_search_filters() == {"event_type": "WORKFLOW_FAILED"}
        st.session_state["audit_search_filters"] = "garbage"
        assert audit_search_filters() == {}
    finally:
        st.session_state.pop("audit_search_filters", None)
    assert audit_search_filters() == {}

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


# --------------------------------------------------------------------- #
# Evidence chain (issue #348): the redacted correlation projection
# --------------------------------------------------------------------- #


def _correlation_payload():
    return {
        "workflow": {
            "workflow_id": "w-1",
            "organization_id": "org-a",
            "project_name": "correlation-chain",
            "current_state": "awaiting_gate",
            "task_total": 2,
            "task_open": 1,
            "blocking_gate": {"gate_id": "gate_requirements_approval",
                              "decision": "pending"},
        },
        "events": [
            {
                "event_id": "e-1", "event_type": "WORKFLOW_CREATED",
                "aggregate_id": "w-1", "aggregate_type": "workflow",
                "actor_id": "alice", "timestamp": "2026-12-08T09:00:00+00:00",
                "correlation_id": "corr-1", "causation_id": None,
                "sequence": 1, "schema_version": "1.0",
            },
            {
                "event_id": "e-2", "event_type": "WORKFLOW_STATE_CHANGED",
                "aggregate_id": "w-1", "aggregate_type": "workflow",
                "actor_id": "alice", "timestamp": "2026-12-08T09:01:00+00:00",
                "correlation_id": "corr-1", "causation_id": "cause-1",
                "sequence": 2, "schema_version": "1.0",
            },
        ],
        "event_count": 2,
        "total_recorded_events": 2,
        "truncated": False,
        "limit": 200,
        "unlinked": {
            "task_executions": "no authoritative workflow_id edge",
            "artifacts": "project-keyed",
        },
        "freshness": {"source": "pipeline runtime snapshot + event store",
                      "fetched_at": "2026-12-08T09:05:00+00:00"},
    }


def test_fetch_correlation_requests_tenant_scoped_projection_with_limit():
    client = FakeFactoryClient(
        {"/api/v1/execution/w-1/correlation": _correlation_payload()}
    )

    payload = fetch_correlation(client, "org-a", "w-1")

    assert client.calls == [
        ("/api/v1/execution/w-1/correlation",
         {"organization_id": "org-a", "limit": CORRELATION_EVENT_LIMIT})
    ]
    assert payload["workflow"]["workflow_id"] == "w-1"


def test_fetch_correlation_rejects_a_non_mapping_payload():
    client = FakeFactoryClient({"/api/v1/execution/w-1/correlation": ["nope"]})

    try:
        fetch_correlation(client, "org-a", "w-1")
    except DORAPIError:
        pass
    else:
        raise AssertionError("invalid correlation format was accepted")


def test_correlation_event_rows_show_chain_order_and_missing_values():
    rows = correlation_event_rows(_correlation_payload()["events"])

    assert [row["#"] for row in rows] == ["1", "2"]
    assert rows[0]["Korrelation"] == "corr-1"
    assert rows[0]["Kausalitet"] == "—"  # None renders as an explicit dash
    assert rows[1]["Kausalitet"] == "cause-1"


def test_correlation_event_rows_fail_closed_on_unexpected_shapes():
    assert correlation_event_rows(None) == []
    rows = correlation_event_rows([None, "garbage"])
    assert [row["Hændelse"] for row in rows] == ["unknown", "unknown"]


def test_unlinked_gaps_are_named_with_their_reasons():
    lines = unlinked_gap_lines(_correlation_payload()["unlinked"])

    assert lines == [
        "artifacts: project-keyed",
        "task_executions: no authoritative workflow_id edge",
    ]


def test_unlinked_gaps_fail_closed_when_section_is_missing():
    lines = unlinked_gap_lines(None)
    assert lines == [
        "Kilder uden workflow-kant: ukendt (responsen manglede unlinked-sektionen)."
    ]


def test_render_evidence_chain_requires_an_organization():
    client = FakeFactoryClient({})
    render_evidence_chain(client, "", [{"workflow_id": "w-1"}], "2026-12-08")

    assert client.calls == []  # fail-closed: nothing requested, nothing shown


def test_render_evidence_chain_without_executions_requests_nothing():
    client = FakeFactoryClient({})
    render_evidence_chain(client, "org-a", [], "2026-12-08")

    assert client.calls == []


def test_render_evidence_chain_reports_unreadable_projections_visibly():
    client = FakeFactoryClient(
        {}, failures={"/api/v1/execution/w-1/correlation"}
    )
    render_evidence_chain(
        client, "org-a", [{"workflow_id": "w-1"}], "2026-12-08"
    )

    assert client.calls == [
        ("/api/v1/execution/w-1/correlation",
         {"organization_id": "org-a", "limit": CORRELATION_EVENT_LIMIT})
    ]


# --------------------------------------------------------------------- #
# Queue and workers (issue #348): the durable queue projection
# --------------------------------------------------------------------- #


def _queue_payload():
    return {
        "summary": {"pending": 1, "leased": 2, "completed": 0,
                    "dead_letter": 1, "unknown": 0, "total": 4},
        "messages": [
            {
                "message_id": "m-1", "topic": "domain", "status": "leased",
                "attempts": 1, "worker_id": "worker-a",
                "lease_until": "2026-12-08T09:40:00+00:00",
                "lease_state": "active", "last_error": None,
                "created_at": "2026-12-08T09:30:00+00:00",
                "updated_at": "2026-12-08T09:35:00+00:00",
            },
            {
                "message_id": "m-2", "topic": "security", "status": "dead_letter",
                "attempts": 5, "worker_id": None, "lease_until": None,
                "lease_state": "none", "last_error": "worker crashed",
                "created_at": "2026-12-08T09:30:00+00:00",
                "updated_at": "2026-12-08T09:31:00+00:00",
            },
        ],
        "message_count": 2,
        "limit": 50,
        "workers": [
            {"service_id": "worker-a", "capabilities": ["domain", "arch"],
             "disabled": False, "instance_id": "inst-1",
             "last_seen_at": "2026-12-08T09:36:00+00:00", "freshness": "fresh",
             "registered_at": "2026-12-01", "updated_at": "2026-12-08"},
            {"service_id": "worker-old", "capabilities": [], "disabled": True,
             "instance_id": None, "last_seen_at": None, "freshness": "unknown",
             "registered_at": "2026-12-01", "updated_at": "2026-12-02"},
        ],
        "worker_freshness": {"status": "derived", "threshold_seconds": 180,
                             "fresh": 1, "stale": 0, "unknown": 1,
                             "note": "derived from persisted heartbeats"},
        "freshness": {"source": "runtime_queue_messages",
                      "fetched_at": "2026-12-08T09:36:00+00:00"},
    }


def _feed_payload():
    return {
        "events": [
            {
                "event_id": "e-1", "event_type": "WORKFLOW_CREATED",
                "aggregate_id": "w-1", "aggregate_type": "workflow",
                "actor_id": "alice", "timestamp": "2026-12-08T09:00:00+00:00",
                "correlation_id": "corr-1", "causation_id": None,
                "sequence": 1, "schema_version": "1.0",
            },
            {
                "event_id": "e-2", "event_type": "WORKFLOW_STATE_CHANGED",
                "aggregate_id": "w-1", "aggregate_type": "workflow",
                "actor_id": "alice", "timestamp": "2026-12-08T09:01:00+00:00",
                "correlation_id": "corr-1", "causation_id": "cause-1",
                "sequence": 2, "schema_version": "1.0",
            },
        ],
        "event_count": 2,
        "limit": EVENT_FEED_LIMIT,
        "has_more": False,
        "cursor": {"timestamp": "2026-12-08T09:01:00+00:00", "id": "e-2"},
        "freshness": {"source": "domain_events",
                      "fetched_at": "2026-12-08T09:36:00+00:00"},
    }


def _authority_payload():
    return {
        "summary": {"granted": 1, "denied": 2},
        "decisions": [
            {
                "event_id": "e-2", "decision": "denied",
                "timestamp": "2026-12-08T09:01:00+00:00",
                "actor_id": "alice", "aggregate_id": "resource-1",
                "aggregate_type": "workflow", "correlation_id": "cmd-2",
                "command_id": "cmd-2", "command_type": "gate_approved",
                "capability_id": "gate.approve", "resource_id": "resource-1",
                "resource_organization_id": "org-a",
                "reason_code": "missing_capability", "reason": "denied by policy",
            },
            None,
            "garbage",
        ],
        "decision_count": 3,
        "limit": AUTHORITY_ROW_LIMIT,
        "grants": [
            {
                "actor_id": "alice", "role_definition_id": "role-pm",
                "role_name": "Product manager",
                "capabilities": ["pipeline.start", "gate.approve"],
                "assigned_at": "2026-12-01T10:00:00+00:00",
            },
            {"actor_id": "bob"},
        ],
        "grant_count": 2,
        "freshness": {"source": "domain_events (authorization audit)",
                      "fetched_at": "2026-12-08T09:36:00+00:00"},
    }


def test_fetch_event_feed_requests_tenant_scoped_projection():
    client = FakeFactoryClient({"/api/v1/execution/feed": _feed_payload()})

    payload = fetch_event_feed(client, "org-a")

    assert client.calls == [
        ("/api/v1/execution/feed",
         {"organization_id": "org-a", "limit": EVENT_FEED_LIMIT})
    ]
    assert payload["event_count"] == 2


def test_fetch_event_feed_replays_from_a_complete_cursor():
    client = FakeFactoryClient({"/api/v1/execution/feed": _feed_payload()})
    cursor = {"timestamp": "2026-12-08T09:01:00+00:00", "id": "e-2"}

    fetch_event_feed(client, "org-a", cursor)

    assert client.calls[-1][1] == {
        "organization_id": "org-a",
        "limit": EVENT_FEED_LIMIT,
        "after_timestamp": "2026-12-08T09:01:00+00:00",
        "after_id": "e-2",
    }


def test_fetch_event_feed_ignores_incomplete_cursors():
    client = FakeFactoryClient({"/api/v1/execution/feed": _feed_payload()})

    fetch_event_feed(client, "org-a", {"id": "e-2"})
    fetch_event_feed(client, "org-a", "garbage")

    assert all(
        "after_id" not in params for _, params in client.calls
    )


def test_fetch_event_feed_rejects_a_non_mapping_payload():
    client = FakeFactoryClient({"/api/v1/execution/feed": ["not-a-mapping"]})

    try:
        fetch_event_feed(client, "org-a")
    except DORAPIError as exc:
        assert exc.status_code == 502
    else:
        raise AssertionError("expected DORAPIError")


def test_fetch_authority_requests_tenant_scoped_projection():
    client = FakeFactoryClient({"/api/v1/execution/authority": _authority_payload()})

    payload = fetch_authority(client, "org-a")

    assert client.calls == [
        ("/api/v1/execution/authority",
         {"organization_id": "org-a", "limit": AUTHORITY_ROW_LIMIT})
    ]
    assert payload["summary"]["denied"] == 2


def test_fetch_authority_rejects_a_non_mapping_payload():
    client = FakeFactoryClient({"/api/v1/execution/authority": ["bad"]})

    try:
        fetch_authority(client, "org-a")
    except DORAPIError as exc:
        assert exc.status_code == 502
    else:
        raise AssertionError("expected DORAPIError")


def test_event_feed_rows_project_redacted_events_in_feed_order():
    rows = event_feed_rows(_feed_payload()["events"])

    assert [row["Hændelse"] for row in rows] == [
        "WORKFLOW_CREATED", "WORKFLOW_STATE_CHANGED",
    ]
    assert rows[0]["Workflow"] == "w-1"
    assert rows[0]["Aktor"] == "alice"


def test_event_feed_rows_fail_closed_on_unexpected_shapes():
    assert event_feed_rows(None) == []
    rows = event_feed_rows([None, "garbage"])
    assert [row["Hændelse"] for row in rows] == ["unknown", "unknown"]


def test_render_event_feed_requires_an_organization():
    client = FakeFactoryClient({})
    render_event_feed(client, "", "2026-12-08")

    assert client.calls == []  # fail-closed: nothing requested, nothing shown


def test_authority_decision_rows_project_the_audit_contract():
    rows = authority_decision_rows(_authority_payload()["decisions"])

    assert [row["Afgørelse"] for row in rows] == [
        "denied", "unknown", "unknown",
    ]
    assert rows[0]["Kapabilitet"] == "gate.approve"
    assert rows[0]["Årsag"] == "missing_capability"


def test_authority_decision_rows_fail_closed_on_unexpected_shapes():
    assert authority_decision_rows(None) == []


def test_authority_grant_rows_join_role_names_and_capabilities():
    rows = authority_grant_rows(_authority_payload()["grants"])

    assert rows[0]["Rolle"] == "Product manager"
    assert rows[0]["Kapabiliteter"] == "pipeline.start, gate.approve"
    assert rows[1]["Kapabiliteter"] == "—"  # missing values are explicit


def test_authority_grant_rows_fail_closed_on_unexpected_shapes():
    assert authority_grant_rows(None) == []
    rows = authority_grant_rows([None])
    assert rows == [{"Aktør": "unknown", "Rolle": "—",
                     "Kapabiliteter": "—", "Tildelt": "—"}]


def test_render_authority_requires_an_organization():
    client = FakeFactoryClient({})
    render_authority(client, "", "2026-12-08")

    assert client.calls == []  # fail-closed: nothing requested, nothing shown


def test_render_event_feed_requests_the_tenant_scoped_feed():
    client = FakeFactoryClient({"/api/v1/execution/feed": _feed_payload()})

    render_event_feed(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/feed",
         {"organization_id": "org-a", "limit": EVENT_FEED_LIMIT})
    ]


def test_render_event_feed_reports_unreadable_projections_visibly():
    client = FakeFactoryClient({}, failures={"/api/v1/execution/feed"})

    render_event_feed(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/feed",
         {"organization_id": "org-a", "limit": EVENT_FEED_LIMIT})
    ]


def test_render_authority_requests_the_tenant_scoped_projection():
    client = FakeFactoryClient({"/api/v1/execution/authority": _authority_payload()})

    render_authority(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/authority",
         {"organization_id": "org-a", "limit": AUTHORITY_ROW_LIMIT})
    ]


def _alerts_payload():
    return {
        "alerts": [
            {
                "component": "queue", "severity": "critical",
                "observed": 1, "threshold": 0,
                "detail": "dead-letter messages require operator attention",
            },
            {
                "component": "authority", "severity": "warning",
                "observed": 5, "threshold": 5,
                "detail": "authorization denials within the last 24 hours",
            },
            None,
        ],
        "alert_count": 3,
        "thresholds": {"dead_letter_messages": 0,
                       "denied_authorizations_24h": 5},
        "freshness": {"source": "runtime_queue_messages",
                      "fetched_at": "2026-12-08T09:36:00+00:00"},
    }


def test_fetch_alerts_requests_the_derived_projection():
    client = FakeFactoryClient({"/api/v1/execution/alerts": _alerts_payload()})

    payload = fetch_alerts(client, "org-a")

    assert client.calls == [
        ("/api/v1/execution/alerts", {"organization_id": "org-a"})
    ]
    assert payload["alert_count"] == 3


def test_alert_summary_never_counts_unknown_severities_as_green():
    counts = summarize_alerts(_alerts_payload()["alerts"])

    assert counts == {"critical": 1, "warning": 1, "unknown": 1}
    assert summarize_alerts(None) == {"critical": 0, "warning": 0, "unknown": 0}
    assert summarize_alerts(["garbage"])["unknown"] == 1


def test_alert_rows_project_observation_and_threshold():
    rows = alert_rows(_alerts_payload()["alerts"])

    assert rows[0]["Alvorlighed"] == "critical"
    assert rows[0]["Observation"] == "1"
    assert rows[0]["Tærskel"] == "0"
    assert rows[2]["Komponent"] == "unknown"


def test_alert_rows_fail_closed_on_unexpected_shapes():
    assert alert_rows(None) == []


def test_render_alerts_requires_an_organization():
    client = FakeFactoryClient({})
    render_alerts(client, "", "2026-12-08")

    assert client.calls == []  # fail-closed: nothing requested, nothing shown


def test_render_alerts_requests_the_derived_projection():
    client = FakeFactoryClient({"/api/v1/execution/alerts": _alerts_payload()})

    render_alerts(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/alerts", {"organization_id": "org-a"})
    ]


def test_render_alerts_reports_unreadable_projections_visibly():
    client = FakeFactoryClient({}, failures={"/api/v1/execution/alerts"})

    render_alerts(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/alerts", {"organization_id": "org-a"})
    ]


def test_fetch_queue_ops_requests_tenant_scoped_projection():
    client = FakeFactoryClient({"/api/v1/execution/queue": _queue_payload()})

    payload = fetch_queue_ops(client, "org-a")

    assert client.calls == [
        ("/api/v1/execution/queue",
         {"organization_id": "org-a", "limit": QUEUE_ROW_LIMIT})
    ]
    assert payload["summary"]["total"] == 4


def test_fetch_queue_ops_rejects_a_non_mapping_payload():
    client = FakeFactoryClient({"/api/v1/execution/queue": ["nope"]})

    try:
        fetch_queue_ops(client, "org-a")
    except DORAPIError:
        pass
    else:
        raise AssertionError("invalid queue format was accepted")


def test_queue_message_rows_show_lease_and_missing_values():
    rows = queue_message_rows(_queue_payload()["messages"])

    assert rows[0]["Lease"] == "aktiv til 2026-12-08T09:40:00+00:00"
    assert rows[0]["Worker"] == "worker-a"
    assert rows[1]["Lease"] == "none"
    assert rows[1]["Worker"] == "—"


def test_queue_message_rows_fail_closed_on_unexpected_shapes():
    assert queue_message_rows(None) == []
    rows = queue_message_rows([None, "garbage"])
    assert [row["Status"] for row in rows] == ["unknown", "unknown"]


def test_correlation_queue_rows_project_the_workflows_messages():
    queue = {
        "messages": [
            {
                "message_id": "m-1", "topic": "factory.work", "status": "pending",
                "attempts": 0, "worker_id": None, "workflow_id": "w-1",
                "lease_until": None, "lease_state": "none", "last_error": None,
                "created_at": "2026-12-08T09:30:00+00:00",
                "updated_at": "2026-12-08T09:31:00+00:00",
            },
            None,
            "garbage",
        ],
        "message_count": 1,
    }

    rows = correlation_queue_rows(queue)

    assert [row["Emne"] for row in rows] == ["factory.work", "unknown", "unknown"]


def test_correlation_queue_rows_fail_closed_on_unexpected_shapes():
    assert correlation_queue_rows(None) == []
    assert correlation_queue_rows("garbage") == []
    assert correlation_queue_rows({}) == []


def test_worker_rows_keep_disabled_workers_visible():
    rows = worker_rows(_queue_payload()["workers"])

    assert rows[0] == {"Worker": "worker-a",
                       "Kapabiliteter": "domain, arch", "Status": "aktiv",
                       "Instans": "inst-1",
                       "Seneste heartbeat": "2026-12-08T09:36:00+00:00",
                       "Friskhed": "fresh"}
    assert rows[1] == {"Worker": "worker-old",
                       "Kapabiliteter": "—", "Status": "deaktiveret",
                       "Instans": "—", "Seneste heartbeat": "—",
                       "Friskhed": "unknown"}


def test_worker_rows_fail_closed_on_unexpected_shapes():
    assert worker_rows(None) == []
    rows = worker_rows([None])
    assert rows == [{"Worker": "unknown", "Kapabiliteter": "—", "Status": "unknown",
                     "Instans": "—", "Seneste heartbeat": "—", "Friskhed": "unknown"}]


def test_llm_call_rows_project_the_governed_calls():
    rows = llm_call_rows([
        {
            "idempotency_key": "call-1",
            "prompt_fingerprint": "f" * 64,
            "status": "completed",
            "failure_class": None,
            "lease_state": "closed",
            "updated_at": "2026-12-12T12:00:00+00:00",
        },
        {
            "idempotency_key": "call-2",
            "prompt_fingerprint": "a" * 64,
            "status": "failed",
            "failure_class": "provider_timeout",
            "lease_state": "stale",
            "updated_at": None,
        },
    ])

    assert rows[0] == {"Nøgle": "call-1", "Fingeraftryk": "f" * 64,
                       "Status": "completed", "Fejlklasse": "—",
                       "Lease": "closed",
                       "Opdateret": "2026-12-12T12:00:00+00:00"}
    assert rows[1] == {"Nøgle": "call-2", "Fingeraftryk": "a" * 64,
                       "Status": "failed",
                       "Fejlklasse": "provider_timeout", "Lease": "stale",
                       "Opdateret": "—"}


def test_llm_call_rows_fail_closed_on_unexpected_shapes():
    assert llm_call_rows(None) == []
    rows = llm_call_rows([None])
    assert rows == [{"Nøgle": "unknown", "Fingeraftryk": "—", "Status": "unknown",
                     "Fejlklasse": "—", "Lease": "—", "Opdateret": "—"}]


def test_queue_summary_never_counts_unknowns_as_green():
    counts = summarize_queue_ops({"pending": 1, "leased": "bad", "dead_letter": 2,
                                  "unknown": 3, "total": 9})

    assert counts == {"pending": 1, "leased": 0, "dead_letter": 2,
                      "unknown": 3, "total": 9}
    assert summarize_queue_ops(None)["unknown"] == 0


def test_render_queue_ops_requires_an_organization():
    client = FakeFactoryClient({})
    render_queue_ops(client, "", "2026-12-08")

    assert client.calls == []


def test_render_queue_ops_reports_unreadable_projections_visibly():
    client = FakeFactoryClient({}, failures={"/api/v1/execution/queue"})
    render_queue_ops(client, "org-a", "2026-12-08")

    assert client.calls == [
        ("/api/v1/execution/queue",
         {"organization_id": "org-a", "limit": QUEUE_ROW_LIMIT})
    ]


def test_correlation_receipt_rows_project_the_workflows_receipts():
    receipts = {
        "executions": [
            {
                "execution_id": "exec-linked", "task_type": "code",
                "capability_id": "pipeline.code", "status": "succeeded",
                "actor_id": "actor-1", "error_code": None,
                "created_at": "2026-12-08T09:30:00+00:00",
                "updated_at": "2026-12-08T09:31:00+00:00",
            },
            None,
            "garbage",
        ],
        "receipt_count": 3,
    }

    rows = correlation_receipt_rows(receipts)

    assert [row["Eksekvering"] for row in rows] == [
        "exec-linked", "unknown", "unknown",
    ]
    assert rows[0]["Status"] == "succeeded"


def test_correlation_receipt_rows_fail_closed_on_unexpected_shapes():
    assert correlation_receipt_rows(None) == []
    assert correlation_receipt_rows("garbage") == []
    assert correlation_receipt_rows({}) == []


def test_correlation_artifact_rows_project_the_workflows_acceptances():
    artifacts = {
        "acceptances": [
            {
                "acceptance_id": "acc-1", "repository": "owner/repo",
                "bundle_fingerprint": "b" * 64,
                "contract_id": "artifact-acceptance-contract",
                "contract_version": "1",
                "accepted_by": "alice",
                "accepted_at": "2026-12-08T09:30:00+00:00",
            },
            None,
            "garbage",
        ],
        "acceptance_count": 3,
    }

    rows = correlation_artifact_rows(artifacts)

    assert [row["Acceptance"] for row in rows] == ["acc-1", "unknown", "unknown"]
    assert rows[0]["Godkendt af"] == "alice"


def test_correlation_artifact_rows_fail_closed_on_unexpected_shapes():
    assert correlation_artifact_rows(None) == []
    assert correlation_artifact_rows("garbage") == []
    assert correlation_artifact_rows({}) == []


def test_correlation_certificate_rows_project_the_workflows_certificates():
    certificates = {
        "certificates": [
            {
                "certificate_id": "cert-1", "candidate_id": "cand-1",
                "result": "pass",
                "contract_id": "delivery-contract",
                "contract_version": "1",
                "certified_by": "alice",
                "certified_at": "2026-12-08T09:30:00+00:00",
            },
            None,
            "garbage",
        ],
        "certificate_count": 3,
    }

    rows = correlation_certificate_rows(certificates)

    assert [row["Certifikat"] for row in rows] == [
        "cert-1", "unknown", "unknown",
    ]
    assert rows[0]["Resultat"] == "pass"


def test_correlation_certificate_rows_fail_closed_on_unexpected_shapes():
    assert correlation_certificate_rows(None) == []
    assert correlation_certificate_rows("garbage") == []
    assert correlation_certificate_rows({}) == []


def test_correlation_job_rows_project_the_workflows_agent_jobs():
    jobs = {
        "jobs": [
            {
                "job_id": "job-1", "task_id": "task-1",
                "task_type": "generate_architecture", "role": "architect",
                "attempt": 2, "status": "failed",
                "agent": {
                    "model": "mistral-large", "brand": "mistral",
                    "tool": "claude-code",
                },
                "error": "lint failed",
                "duration_seconds": 12.34,
            },
            None,
            "garbage",
        ],
        "job_count": 3,
    }

    rows = correlation_job_rows(jobs)

    assert [row["Job"] for row in rows] == ["job-1", "unknown", "unknown"]
    assert rows[0]["Rolle"] == "architect"
    assert rows[0]["Opgavetype"] == "generate_architecture"
    assert rows[0]["Status"] == "failed"
    assert rows[0]["Forsøg"] == "2"
    assert rows[0]["Agent"] == "mistral-large · mistral · claude-code"
    assert rows[0]["Varighed"] == "12.3s"
    assert rows[0]["Fejl"] == "lint failed"


def test_correlation_job_rows_handle_missing_agent_and_duration():
    jobs = {
        "jobs": [
            {
                "job_id": "job-2", "task_type": "generate_contracts",
                "role": "contract-designer", "attempt": 1,
                "status": "queued", "agent": {},
                "error": None, "duration_seconds": None,
            }
        ]
    }

    rows = correlation_job_rows(jobs)

    assert rows[0]["Agent"] == "—"
    assert rows[0]["Varighed"] == "—"
    assert rows[0]["Fejl"] == "—"


def test_correlation_job_rows_fail_closed_on_unexpected_shapes():
    assert correlation_job_rows(None) == []
    assert correlation_job_rows("garbage") == []
    assert correlation_job_rows({}) == []


def test_correlation_task_budget_rows_project_the_task_budgets():
    task_budgets = [
        {
            "task_id": "task-1", "task_type": "generate_architecture",
            "attempt_count": 2, "budget_total_tokens": 4000,
            "budget_source": "task", "spent_total_tokens": 3200,
            "utilisation": 0.8, "escalation": "warning",
            "spent_cost_usd": 0.0123,
        },
        {
            "task_id": "task-2", "task_type": "generate_contracts",
            "attempt_count": 1, "budget_total_tokens": None,
            "budget_source": "undeclared", "spent_total_tokens": 20,
            "utilisation": None, "escalation": "undeclared",
            "spent_cost_usd": None,
        },
        None,
        "garbage",
    ]

    rows = correlation_task_budget_rows(task_budgets)

    assert [row["Opgave"] for row in rows] == [
        "task-1", "task-2", "unknown", "unknown",
    ]
    assert rows[0]["Budget"] == "4000 tok."
    assert rows[0]["Forbrug"] == "3200 tok."
    assert rows[0]["Udnyttelse"] == "80%"
    assert rows[0]["Eskalering"] == "warning"
    assert rows[0]["Omkostning"] == "0.0123 USD"
    assert rows[1]["Budget"] == "ikke deklareret"
    assert rows[1]["Udnyttelse"] == "—"
    assert rows[1]["Eskalering"] == "undeclared"
    assert rows[1]["Omkostning"] == "—"


def test_correlation_task_budget_rows_mark_an_authoritative_stop():
    rows = correlation_task_budget_rows(
        [
            {
                "task_id": "task-9", "task_type": "generate_code",
                "attempt_count": 1, "budget_total_tokens": 1000,
                "budget_source": "task", "spent_total_tokens": 1100,
                "utilisation": 1.1, "escalation": "critical",
                "stopped": True,
            },
            {
                "task_id": "task-8", "task_type": "generate_code",
                "attempt_count": 1, "budget_total_tokens": 1000,
                "budget_source": "task", "spent_total_tokens": 500,
                "utilisation": 0.5, "escalation": "none",
                "stopped": False,
            },
        ]
    )

    assert rows[0]["Eskalering"] == "critical (stoppet)"
    assert rows[1]["Eskalering"] == "none"


def test_correlation_task_budget_rows_report_unknown_spend_explicitly():
    rows = correlation_task_budget_rows(
        [
            {
                "task_id": "task-3", "task_type": "generate_code",
                "attempt_count": 1, "budget_total_tokens": 1000,
                "budget_source": "organization_default",
                "spent_total_tokens": None, "utilisation": None,
                "escalation": "unknown", "spent_cost_usd": None,
            }
        ]
    )

    assert rows[0]["Forbrug"] == "ukendt"
    assert rows[0]["Udnyttelse"] == "—"
    assert rows[0]["Eskalering"] == "unknown"


def test_correlation_task_budget_rows_fail_closed_on_unexpected_shapes():
    assert correlation_task_budget_rows(None) == []
    assert correlation_task_budget_rows("garbage") == []
    assert correlation_task_budget_rows({}) == []


def test_correlation_task_dod_rows_project_the_dod_results():
    tasks = [
        {
            "task_id": "task-1", "task_type": "generate_architecture",
            "status": "succeeded", "dod": {"passed": True, "failed_items": []},
        },
        {
            "task_id": "task-2", "task_type": "generate_code",
            "status": "failed",
            "dod": {"passed": False, "failed_items": ["code_diff_present"]},
        },
        {
            "task_id": "task-3", "task_type": "generate_tests",
            "status": "pending", "dod": None,
        },
        {
            "task_id": "task-4", "task_type": "run_tests",
            "status": "pending", "dod": {"passed": None, "failed_items": []},
        },
        None,
        "garbage",
    ]

    rows = correlation_task_dod_rows(tasks)

    assert [row["DoD"] for row in rows] == [
        "bestået", "ikke bestået", "ukendt", "ukendt", "unknown", "unknown",
    ]
    assert rows[0]["Fejlende items"] == "—"
    assert rows[1]["Fejlende items"] == "code_diff_present"
    assert rows[2]["Fejlende items"] == "—"


def test_correlation_task_dod_rows_fail_closed_on_unexpected_shapes():
    assert correlation_task_dod_rows(None) == []
    assert correlation_task_dod_rows("garbage") == []
    assert correlation_task_dod_rows({}) == []


# --------------------------------------------------------------------- #
# Drill-down and the merged, source-labelled evidence timeline
# --------------------------------------------------------------------- #


def test_evidence_workflow_candidates_keep_only_drillable_rows():
    executions = [
        {"workflow_id": "w-2", "project_name": "b", "current_state": "running"},
        {"workflow_id": "", "project_name": "edgeless"},
        {"project_name": "no-id"},
        None,
    ]

    candidates = evidence_workflow_candidates(executions)

    assert [row["workflow_id"] for row in candidates] == ["w-2"]
    assert evidence_workflow_candidates(None) == []
    assert evidence_workflow_candidates("garbage") == []


def test_select_evidence_workflow_defaults_to_the_most_recent():
    executions = [
        {"workflow_id": "w-2"},
        {"workflow_id": "w-1"},
    ]

    assert select_evidence_workflow(executions) == "w-2"
    assert select_evidence_workflow(executions, "w-1") == "w-1"
    # A stale selection (workflow no longer present) falls back, never crashes.
    assert select_evidence_workflow(executions, "w-9") == "w-2"
    assert select_evidence_workflow([], "w-1") is None
    assert select_evidence_workflow(None) is None


def _timeline_payload():
    return {
        "events": [
            {
                "event_id": "e-1", "event_type": "WORKFLOW_CREATED",
                "actor_id": "alice", "timestamp": "2026-12-08T09:00:00+00:00",
            },
            None,
        ],
        "queue": {
            "messages": [
                {
                    "message_id": "m-1", "topic": "factory.work",
                    "status": "leased",
                    "updated_at": "2026-12-08T09:35:00+00:00",
                }
            ]
        },
        "receipts": {
            "executions": [
                {
                    "execution_id": "exec-1", "task_type": "code",
                    "status": "succeeded",
                    "updated_at": "2026-12-08T09:20:00+00:00",
                }
            ]
        },
        "artifacts": {
            "acceptances": [
                {
                    "acceptance_id": "acc-1", "accepted_by": "alice",
                    "accepted_at": "2026-12-08T10:00:00+00:00",
                }
            ]
        },
        "certificates": {
            "certificates": [
                {
                    "certificate_id": "cert-1", "result": "pass",
                    "certified_at": "2026-12-08T10:30:00+00:00",
                }
            ]
        },
        "jobs": {
            "jobs": [
                {
                    "job_id": "job-1", "task_type": "generate_architecture",
                    "status": "succeeded",
                    "finished_at": "2026-12-08T09:45:00+00:00",
                },
                {
                    "job_id": "job-2", "task_type": "generate_contracts",
                    "status": "queued", "finished_at": None,
                    "started_at": None,
                    "created_at": "2026-12-08T11:00:00+00:00",
                },
                None,
            ]
        },
    }


def test_timeline_merges_all_sources_newest_first():
    rows = correlation_timeline_rows(_timeline_payload())

    assert [row["Id"] for row in rows] == [
        "job-2", "cert-1", "acc-1", "job-1", "m-1", "exec-1", "e-1",
        "unknown", "unknown",
    ]
    assert [row["Kilde"] for row in rows] == [
        "agentjob", "certifikat", "acceptance", "agentjob", "kø",
        "kvittering", "hændelse", "hændelse", "agentjob",
    ]
    assert rows[0]["Status"] == "queued"
    assert rows[3]["Status"] == "succeeded"
    assert rows[3]["Hændelse"] == "generate_architecture"
    assert rows[-2]["Hændelse"] == "unknown"


def test_timeline_sorts_unparseable_timestamps_last_without_dropping():
    payload = {
        "events": [
            {
                "event_id": "e-2", "event_type": "WORKFLOW_STATE_CHANGED",
                "actor_id": "alice", "timestamp": "not-a-timestamp",
            },
            {
                "event_id": "e-1", "event_type": "WORKFLOW_CREATED",
                "actor_id": "alice", "timestamp": "2026-12-08T09:00:00+00:00",
            },
        ]
    }

    rows = correlation_timeline_rows(payload)

    assert [row["Id"] for row in rows] == ["e-1", "e-2"]
    assert rows[1]["Tidspunkt"] == "—"


def test_timeline_fail_closed_on_unexpected_shapes():
    assert correlation_timeline_rows(None) == []
    assert correlation_timeline_rows("garbage") == []
    assert correlation_timeline_rows({}) == []
    # Sections of the wrong shape are ignored, not invented.
    assert correlation_timeline_rows({"events": "nope", "queue": 7}) == []


def test_correlation_agent_log_rows_project_the_workflows_logs():
    logs = {
        "logs": [
            {
                "reference": "sha256:" + "a" * 64,
                "size": 38,
                "created_at": "2026-12-10T12:00:00+00:00",
            },
            None,
            "garbage",
        ],
        "log_count": 3,
    }

    rows = correlation_agent_log_rows(logs)

    assert [row["Reference"] for row in rows] == [
        "sha256:" + "a" * 64,
        "unknown",
        "unknown",
    ]
    assert rows[0]["Størrelse"] == "38"
    assert rows[0]["Uploadet"] == "2026-12-10T12:00:00+00:00"
    assert rows[1]["Uploadet"] == "unknown"


def test_correlation_agent_log_rows_fail_closed_on_unexpected_shapes():
    assert correlation_agent_log_rows(None) == []
    assert correlation_agent_log_rows("garbage") == []
    assert correlation_agent_log_rows({"log_count": 1}) == []
    assert correlation_agent_log_rows({"logs": "garbage"}) == []


def test_correlation_decision_rows_project_the_workflows_gates():
    decisions = {
        "gates": [
            {
                "gate_id": "requirements", "gate_name": "Requirements gate",
                "decision": "approved", "approver": "alice",
                "round": 1, "decided_at": None,
            },
            None,
            "garbage",
        ],
        "gate_count": 3,
    }

    rows = correlation_decision_rows(decisions)

    assert [row["Gate"] for row in rows] == ["requirements", "unknown", "unknown"]
    assert rows[0]["Beslutning"] == "approved"
    assert rows[0]["Godkender"] == "alice"
    assert rows[0]["Besluttet"] == "—"  # no timestamp in the snapshot: honestly null
    assert rows[1]["Beslutning"] == "unknown"


def test_correlation_decision_rows_fail_closed_on_unexpected_shapes():
    assert correlation_decision_rows(None) == []
    assert correlation_decision_rows("garbage") == []
    assert correlation_decision_rows({"gate_count": 1}) == []
    assert correlation_decision_rows({"gates": "garbage"}) == []
