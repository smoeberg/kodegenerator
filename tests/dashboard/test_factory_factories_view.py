"""Fabrik → Fabrikker: pure view functions (decision 48)."""

from dashboard.factory_console import start_pipeline
from dashboard.factory_factories_view import project_rows, startable_projects

FACTORIES = [
    {"factory_id": "software", "name": "Software", "runnable": True},
    {"factory_id": "marketing", "name": "Marketingkampagne", "runnable": False},
]
PROJECTS = [
    {"project_id": "husregel", "name": "Husregel", "factory_id": "software", "key": "husregel", "repository": "husregel"},
    {"project_id": "kampagne", "name": "Kampagne", "factory_id": "marketing", "key": "kampagne", "repository": "kampagne"},
    {"project_id": "ny", "name": "", "factory_id": None, "key": None},
]


def test_only_projects_of_a_running_factory_can_start_a_pipeline() -> None:
    assert [p["project_id"] for p in startable_projects(PROJECTS, FACTORIES)] == ["husregel"]


def test_the_project_table_names_factory_milestones_and_repository() -> None:
    rows = {r["id"]: r for r in project_rows(PROJECTS, FACTORIES)}
    assert rows["husregel"]["fabrik"] == "Software"
    assert rows["husregel"]["milestones"].startswith("husregel-M1")
    assert rows["ny"]["fabrik"] == "— ikke valgt" and rows["ny"]["projekt"] == "ny"
    assert rows["ny"]["repository"] == "—"


def test_the_pipeline_is_started_on_the_project() -> None:
    sent = {}

    class Client:
        def post(self, path, **kwargs):
            sent.update(kwargs)
            return {"workflow_id": "wf"}

    start_pipeline(Client(), "org-a", "", project_id="husregel")
    # Decision 49: the project's approved baseline is used, not an upload.
    assert sent["json"] == {"project_id": "husregel"}
