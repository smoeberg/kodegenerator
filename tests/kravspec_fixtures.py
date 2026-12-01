"""Requirements specs that are ready for the board (decision 49).

Tests that drive a pipeline past the requirements gate need a spec the
requirements validator accepts: scope, out of scope, actors, and acceptance
criteria with ids. These helpers complete a minimal test spec that way; the
validator's own tests use deliberately bad specs instead.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

import yaml


def ready_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    ready = copy.deepcopy(dict(spec))
    ready.setdefault("scope", [str(ready.get("project_description") or "The listed requirements")])
    ready.setdefault("out_of_scope", [])
    ready.setdefault("actors", [{"id": "user", "description": "A user of the system"}])
    if not ready.get("non_functional_requirements"):
        ready.setdefault(
            "quality_requirements_waived",
            {"reason": "test fixture without quality requirements", "decided_by": "test"},
        )
    for requirement in ready.get("requirements") or []:
        criteria = list(requirement.get("acceptance_criteria") or [])
        requirement["acceptance_criteria"] = [
            text if str(text).startswith("AC-") else f"AC-{requirement['id']}-{n}: {text}"
            for n, text in enumerate(criteria, start=1)
        ]
    return ready


def ready_yaml(text: str) -> str:
    return yaml.safe_dump(ready_spec(yaml.safe_load(text)), allow_unicode=True, sort_keys=False)


def approved_context(spec: Mapping[str, Any], **context: Any) -> dict[str, Any]:
    """A pipeline context whose requirements the board has approved in this version.

    For tests that build a workflow past the requirements gate directly.
    """
    from domain.requirements_provenance import requirements_fingerprint

    ready = ready_spec(spec)
    return {
        **context,
        "requirements": ready,
        "gate_approvals": [
            {
                "gate_id": "gate_requirements_approval",
                "approver": "board",
                "decision": "approved",
                "round": 1,
                "requirements_fingerprint": requirements_fingerprint(ready),
            }
        ],
    }


SPEC = {
    "project_name": "fixture",
    "project_description": "A pipeline in a test",
    "requirements": [{"id": "R1", "description": "It works", "acceptance_criteria": ["it works"]}],
}
