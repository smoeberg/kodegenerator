"""The agent log workflow edge (migration 049): write-time, fail-closed."""

import hashlib
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from infrastructure.persistence.factory_run_store import (
    FactoryRunConflict,
    FactoryRunStore,
)
from infrastructure.persistence.models import Base


@pytest.fixture()
def store():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    return FactoryRunStore(sessions)


def _content(role: str = "coder") -> str:
    return json.dumps({"role": role, "stream": ["line-1", "line-2"]})


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def test_the_edge_is_persisted_at_upload_time(store) -> None:
    content = _content()
    reference = store.put_agent_log(
        "org-1", _digest(content), content, workflow_id="wf-1"
    )
    assert reference == f"sha256:{_digest(content)}"
    assert store.agent_log_workflow("org-1", _digest(content)) == "wf-1"

    logs = store.workflow_agent_logs("org-1", "wf-1")
    assert [f"sha256:{row.digest}" for row in logs] == [reference]
    assert logs[0].content == content


def test_an_edgeless_upload_stays_organization_keyed(store) -> None:
    content = _content("test-designer")
    store.put_agent_log("org-1", _digest(content), content)
    assert store.agent_log_workflow("org-1", _digest(content)) is None
    assert store.workflow_agent_logs("org-1", "wf-1") == []


def test_a_contradicting_replay_is_refused_fail_closed(store) -> None:
    content = _content()
    digest = _digest(content)
    store.put_agent_log("org-1", digest, content, workflow_id="wf-1")
    with pytest.raises(FactoryRunConflict, match="already linked to workflow wf-1"):
        store.put_agent_log("org-1", digest, content, workflow_id="wf-2")


def test_idempotent_replay_is_tolerated(store) -> None:
    content = _content()
    digest = _digest(content)
    assert (
        store.put_agent_log("org-1", digest, content, workflow_id="wf-1")
        == store.put_agent_log("org-1", digest, content, workflow_id="wf-1")
    )
    # An edgeless replay of an edged entry tolerates and keeps the edge.
    assert store.put_agent_log("org-1", digest, content) == f"sha256:{digest}"
    assert store.agent_log_workflow("org-1", digest) == "wf-1"
