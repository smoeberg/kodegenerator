from pathlib import Path


RETIRED_DASHBOARD_PATHS = (
    "dashboard/decision_cockpit.py",
    "dashboard/swarm_monitor.py",
    "dashboard/workflow_cockpit.py",
    "dashboard/fixtures.py",
    "dashboard/index.html",
    "dashboard/control_plane_api.py",
    "dashboard/catalog.py",
    "dashboard/security.py",
    "dashboard/pages/00_Project_Lifecycle.py",
    # Removed by the board 1 Dec 2026: Fabriksopsætning is the one place to set up AI.
    "dashboard/multi_bot_control_plane.py",
    "dashboard/governance_catalog.py",
    # Removed 1 Dec 2026: "Formularer" held only a second user editor.
    "dashboard/editable_forms.py",
    "dashboard/form_infrastructure.py",
)


def test_retired_dashboard_surfaces_do_not_exist():
    for path in RETIRED_DASHBOARD_PATHS:
        assert not Path(path).exists(), f"retired dashboard surface restored: {path}"


def test_project_lifecycle_capability_remains_available_in_case_shell():
    case_actions = Path("dashboard/case_shell_actions.py").read_text(encoding="utf-8")

    assert "from dashboard.project_lifecycle import render_project_lifecycle_console" in case_actions
    assert "render_project_lifecycle_console(client, organization_id, item.project)" in case_actions
    assert "Vis avancerede lifecycle-handlinger" in case_actions


def test_the_bot_catalog_has_no_second_editor_in_the_gui():
    for path in ("dashboard/app.py", "dashboard/settings_view.py"):
        source = Path(path).read_text(encoding="utf-8")
        assert "multi_bot_control_plane" not in source
        assert "AI & Governance" not in source