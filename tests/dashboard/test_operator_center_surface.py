from pathlib import Path

APP = Path("dashboard/operator_center.py")
ACTIONS = Path("dashboard/case_shell_actions.py")
VIEWS = Path("dashboard/case_shell_views.py")
WORKBENCH = Path("dashboard/case_workbench.py")
PROJECT_LIFECYCLE = Path("dashboard/project_lifecycle.py")
SETTINGS = Path("dashboard/settings_view.py")
ADMIN_ACCESS = Path("dashboard/admin_access.py")
GREETING = Path("dashboard/copenhagen_greeting.py")
COMPOSE = Path("compose.yml")
CONFIG = Path(".streamlit/config.toml")


def test_operator_center_is_canonical_dashboard_entrypoint():
    compose = COMPOSE.read_text(encoding="utf-8")
    assert "dashboard/operator_center.py" in compose
    assert "--server.port=8501" in compose
    assert "8503" not in compose


def test_operator_center_hides_legacy_streamlit_multipage_chrome():
    assert "showSidebarNavigation = false" in CONFIG.read_text(encoding="utf-8")


def test_operator_center_uses_authenticated_api_client_only():
    source = APP.read_text(encoding="utf-8")
    assert "from dashboard.api_client import DORAPIClient, DORAPIError" in source
    assert "requests." not in source
    assert "urlopen" not in source
    assert "sqlite" not in source.lower()
    assert "psycopg" not in source.lower()


def test_case_shell_preserves_canonical_project_authority():
    app_source = APP.read_text(encoding="utf-8")
    actions_source = ACTIONS.read_text(encoding="utf-8")
    lifecycle_source = PROJECT_LIFECYCLE.read_text(encoding="utf-8")
    assert "/api/v1/control-plane/projects" in app_source
    assert "render_project_lifecycle_console" in actions_source
    assert "/launch" in lifecycle_source
    assert "expected_project_fingerprint" in lifecycle_source


def test_case_shell_uses_backend_gate_authority():
    source = ACTIONS.read_text(encoding="utf-8")
    assert "/api/v1/execution/" in source
    assert "/gates/decide" in source
    assert "/gates/retry" in source
    assert "/gates/rework" in source
    assert 'gate["can_retry"]' in source
    assert 'gate["can_rework"]' in source


def test_operator_center_has_no_local_workflow_transition_engine():
    source = "\n".join(path.read_text(encoding="utf-8") for path in (APP, ACTIONS, VIEWS, WORKBENCH))
    assert "transition_workflow(" not in source
    assert "advance_pipeline(" not in source


def test_case_views_keep_time_aware_danish_greeting():
    views = VIEWS.read_text(encoding="utf-8")
    greeting = GREETING.read_text(encoding="utf-8")
    assert "copenhagen_greeting()" in views
    assert "Europe/Copenhagen" in greeting
    assert 'return "Godmorgen"' in greeting
    assert 'return "God eftermiddag"' in greeting
    assert 'return "Godaften"' in greeting
    assert "greeting()" in views


def test_operator_center_builds_shared_case_workbench():
    source = APP.read_text(encoding="utf-8")
    assert "from dashboard.case_workbench import build_case_workbench" in source
    assert "snapshot = build_case_workbench(projects, executions)" in source
    assert "overview(client, snapshot, execution_error)" in source
    assert "work_view(snapshot)" in source
    assert "cases_view(client, snapshot)" in source
    assert "search_view(client, snapshot)" in source


def test_operator_center_has_case_first_navigation_and_gated_administration():
    source = APP.read_text(encoding="utf-8")
    access = ADMIN_ACCESS.read_text(encoding="utf-8")
    assert 'WORK_NAV = ("Overblik", "Mit arbejde", "Sager", "Søg", "Fabrik")' in source
    assert 'ADMIN_NAV = ("Ingen", "Administration")' in source
    assert '("Ingen", "Administration", "Monitorering")' in source
    assert 'allowed=ADMIN_NAV + ("Monitorering",)' in source
    assert "fetch_organization_admin_status(client, organization_id)" in source
    assert "if admin_status is True:" in source
    assert "if admin_status is not True:" in source
    assert "render_settings(client)" in source
    assert "/api/v1/control-plane/organizations" in access


def test_settings_unifies_supported_administration_surfaces():
    source = SETTINGS.read_text(encoding="utf-8")
    for label in ("Organisationer", "Brugere", "Redmine", "Implementation AI", "System"):
        assert label in source
    assert "_render_project_settings" not in source  # projects: Sager and Fabrik
    assert "render_redmine_integration(client)" in source
    assert "multi_bot_control_plane" not in source


def test_legacy_capabilities_are_contextual_not_top_level():
    source = VIEWS.read_text(encoding="utf-8")
    assert "render_gate_actions(client, item)" in source
    assert "render_execution_detail(client, technical_workflow_id)" in source
    assert "evidence_lookup(client)" in source
    assert "render_project_lifecycle_tools(client, item)" in source


def test_command_center_is_platform_operator_gated_and_uses_existing_api():
    source = APP.read_text(encoding="utf-8")
    assert 'client.get("/api/v1/swarm/ops/health")' in source
    assert 'if nav == "Monitorering":' in source
    assert "render_command_center(client, organization_id)" in source
    assert "if admin_status is not True:" in source
