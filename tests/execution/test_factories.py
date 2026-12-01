"""Factories and projects (decision 48)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from domain.actor import Actor, ActorType
from domain.organization import Organization
from execution import factories
from execution.factories import CUSTOM_SKELETON, FactoryError
from infrastructure.persistence.models import ProjectModel
from runtime.core import DORRuntime
from services.runtime_settings import RuntimeSettingsStore


@pytest.fixture
def dor(tmp_path):
    runtime = DORRuntime(f"sqlite:///{tmp_path / 'dor.db'}")
    runtime.boot()
    runtime.create_organization(Organization(id="org-a", name="org-a"))
    runtime.register_actor(
        Actor(id="alice", type=ActorType.HUMAN, identity="alice"), organization_id="org-a"
    )
    return runtime


def add_project(runtime, project_id: str, name: str) -> None:
    now = datetime.now(timezone.utc)
    with runtime.database.session("org-a") as session:
        session.add(
            ProjectModel(
                id=project_id,
                organization_id="org-a",
                name=name,
                description="",
                status="draft",
                contract_version="1",
                intent={},
                intent_fingerprint="0" * 64,
                project_fingerprint="0" * 64,
                created_by="alice",
                created_at=now,
                updated_at=now,
                revision=0,
            )
        )
        session.commit()


def test_a_projects_milestones_carry_its_name() -> None:
    assert factories.milestone_id(None) == "M1"
    assert factories.milestone_id("husregel") == "husregel-M1"
    assert factories.milestone_id("Husregel register/2", 2) == "Husregel-register-2-M2"
    with pytest.raises(FactoryError):
        factories.project_key("///")


def test_an_own_factory_is_held_to_the_catalog_rules(dor) -> None:
    store = RuntimeSettingsStore(dor.database)
    saved = factories.save_custom(
        store,
        "org-a",
        factory_id="marketing",
        name="Marketingkampagne",
        catalog_yaml=CUSTOM_SKELETON,
        actor="alice",
    )
    assert {r["id"] for r in saved["roles"]} == {
        "project_board",
        "fact_check",
        "producer",
        "reviewer",
    }
    uncontrolled = CUSTOM_SKELETON.replace(
        "controlled_by: [fact_check, reviewer, project_board]", "controlled_by: []"
    )
    with pytest.raises(FactoryError, match="holder ikke"):
        factories.save_custom(
            store, "org-a", factory_id="marketing", name="x", catalog_yaml=uncontrolled, actor="alice"
        )
    for bad in ("software", "X", "a b"):
        with pytest.raises(FactoryError):
            factories.save_custom(
                store, "org-a", factory_id=bad, name="x", catalog_yaml=CUSTOM_SKELETON, actor="alice"
            )
    listed = factories.factories(store, "org-a", software_applied=True)
    assert [(f["factory_id"], f["runnable"]) for f in listed] == [
        ("software", True),
        ("marketing", False),
    ]
    assert factories.factories(store, "org-a", software_applied=False)[0]["factory_id"] == "marketing"


def test_a_pipeline_starts_only_on_a_project_of_the_software_factory(dor) -> None:
    from api.endpoints.pipeline import _require_software_project

    store = RuntimeSettingsStore(dor.database)
    add_project(dor, "husregel", "Husregel-register")
    add_project(dor, "kampagne", "Forårskampagne")
    with pytest.raises(HTTPException) as missing:
        _require_software_project(dor, "org-a", "ukendt")
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as unassigned:
        _require_software_project(dor, "org-a", "husregel")
    assert unassigned.value.status_code == 409

    known = {"software", "marketing"}
    factories.assign(store, "org-a", "husregel", "software", known=known, actor="alice", name="Husregel-register")
    factories.assign(store, "org-a", "kampagne", "marketing", known=known, actor="alice", name="Forårskampagne")
    with pytest.raises(FactoryError):
        factories.assign(store, "org-a", "husregel", "ukendt", known=known, actor="alice")
    assert _require_software_project(dor, "org-a", "husregel") == "husregel-register"
    with pytest.raises(HTTPException) as not_yet:
        _require_software_project(dor, "org-a", "kampagne")
    assert not_yet.value.status_code == 409 and "kan ikke køre" in not_yet.value.detail
    assert factories.project_factories(store, "org-a") == {
        "husregel": "software",
        "kampagne": "marketing",
    }


def test_the_work_plan_is_named_after_the_project(monkeypatch) -> None:
    from execution import pipeline_executors, task_compiler

    seen = {}
    monkeypatch.setattr(
        task_compiler, "compile_work_plan", lambda *a, **k: seen.update(k) or {"ok": True}
    )
    outcome = {"proposal": {}, "contract_fingerprint": "c", "open_findings": []}
    pipeline_executors._compile_contract_work_plan(
        {"workflow_id": "wf", "organization_id": "org-a", "context": {"project_id": "3f2a", "project_key": "husregel"}},
        {"council": {"proposal_fingerprint": "a"}},
        outcome,
    )
    assert seen["milestone_id"] == "husregel-M1"
    pipeline_executors._compile_contract_work_plan(
        {"workflow_id": "wf", "organization_id": "org-a", "context": {}},
        {"council": {"proposal_fingerprint": "a"}},
        outcome,
    )
    assert seen["milestone_id"] == "M1"


def test_the_key_is_readable_unique_and_fixed(dor) -> None:
    store = RuntimeSettingsStore(dor.database)
    known = {"software"}
    first = factories.assign(store, "org-a", "uuid-1111aaaa", "software", known=known, actor="alice", name="Husregel register")
    second = factories.assign(store, "org-a", "uuid-2222bbbb", "software", known=known, actor="alice", name="Husregel register!")
    assert first["key"] == "husregel-register"
    assert second["key"] == "husregel-register-uuid-222"
    again = factories.assign(store, "org-a", "uuid-1111aaaa", "software", known=known, actor="alice", name="Nyt navn")
    assert again["key"] == "husregel-register"  # renaming does not move milestones or repositories
    assert factories.project_keys(store, "org-a") == {
        "uuid-1111aaaa": "husregel-register",
        "uuid-2222bbbb": "husregel-register-uuid-222",
    }
