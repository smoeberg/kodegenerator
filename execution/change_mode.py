"""The councils in a change run: revise what changed, keep the rest (decision 49).

A pipeline started on a project that already has approved contracts is a
change pipeline: its context carries the previous architecture, contracts
and work plan, and the requirements change (added, changed and removed
ids). Each council then works in change mode, if the board has approved its
change prompt (decision 42):

* the proposer gets the previous artefact and the change besides its usual
  input, and the change prompt (``revise_architecture``, ``revise_contracts``,
  ``split_change``) instead of the first-time one;
* the fact check adds one rule: what the change does not touch keeps its id
  (modules, acceptance criteria, work packages). That is what lets the
  milestone keep the code already delivered for it.

Without an approved change prompt the council works as the first time, and
says so in its outcome: the change pipeline then makes the artefact anew,
and packages with new ids are built again.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any

from execution.role_dialogue import DialogueSpec

#: council → (proposer role, change purpose, input key for the previous artefact)
CHANGE_PROMPTS = {
    "architecture": ("architect", "revise_architecture", "previous_architecture"),
    "contracts": ("contract_author", "revise_contracts", "previous_contracts"),
    "tasks": ("task_producer", "split_change", "previous_work_plan"),
}


def change_of(context: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The change a pipeline carries, or None for a first pipeline."""
    change = (context or {}).get("change")
    return dict(change) if isinstance(change, Mapping) and change.get("diff") else None


def change_prompt(council: str) -> Any | None:
    """The approved change prompt of a council, or None while it is not approved."""
    from domain.prompt_registry import default_registry

    role, purpose, _ = CHANGE_PROMPTS[council]
    return default_registry().in_use(role, purpose)


def untouched(change: Mapping[str, Any]) -> set[str]:
    """Requirement ids the change leaves exactly as they were."""
    diff = change["diff"]
    moved = set(diff.get("added") or []) | set(diff.get("changed") or []) | set(diff.get("removed") or [])
    previous = set(change.get("previous_requirement_ids") or [])
    return previous - moved


def _kept_findings(kind: str, missing: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": f"FC-CHANGE-{n}",
            "code": f"{kind}_not_kept",
            "target": item,
            "issue": (
                f"{item} is untouched by the change but missing or renamed; keep it with "
                "the same id so its delivered work can be kept"
            ),
        }
        for n, item in enumerate(missing, start=1)
    ]


def kept_modules(proposal: Mapping[str, Any], change: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Previous modules whose requirements are all untouched must still be there."""
    keep = untouched(change)
    previous = (change.get("previous_architecture") or {}).get("modules") or []
    expected = [
        str(m.get("id"))
        for m in previous
        if m.get("requirement_ids") and set(m["requirement_ids"]) <= keep
    ]
    present = {str(m.get("id")) for m in proposal.get("modules") or []}
    return _kept_findings("module", [m for m in expected if m not in present])


def kept_criteria(proposal: Mapping[str, Any], change: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Previous acceptance criteria of untouched requirements must still be there."""
    keep = untouched(change)
    previous = (change.get("previous_contracts") or {}).get("acceptance_criteria") or []
    expected = [str(c.get("id")) for c in previous if c.get("requirement_id") in keep]
    present = {str(c.get("id")) for c in proposal.get("acceptance_criteria") or []}
    return _kept_findings("criterion", [c for c in expected if c not in present])


def kept_packages(split: Mapping[str, Any], change: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Previous packages whose requirements are all untouched must still be there."""
    keep = untouched(change)
    previous = (change.get("previous_work_plan") or {}).get("packages") or []
    expected = [
        str(p.get("logical_task_id"))
        for p in previous
        if p.get("task_type") != "contract_foundation"
        and p.get("requirement_ids")
        and set(p["requirement_ids"]) <= keep
    ]
    present = {str(p.get("package_id")) for p in split.get("packages") or []}
    return _kept_findings("package", [p for p in expected if p not in present])


KEPT = {"architecture": kept_modules, "contracts": kept_criteria, "tasks": kept_packages}


def change_spec(spec: DialogueSpec, council: str, prompt: Any) -> DialogueSpec:
    """The council's dialogue in change mode: the change prompt and the extra fact check."""
    base: Callable = spec.fact_check
    kept = KEPT[council]

    def fact_check(proposal: Mapping[str, Any], dialogue_input: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [*base(proposal, dialogue_input), *kept(proposal, dialogue_input["requirements_change"])]

    return dataclasses.replace(
        spec,
        name=f"{spec.name}-change",
        proposer_instructions=prompt.text,
        proposer_prompt_version=prompt.ref,
        fact_check=fact_check,
    )


def change_input(council: str, change: Mapping[str, Any]) -> dict[str, Any]:
    """What the proposer and the reviewer see besides their usual input."""
    _, _, key = CHANGE_PROMPTS[council]
    return {
        key: change.get(key) or {},
        "requirements_change": {
            "diff": change["diff"],
            "previous_requirement_ids": list(change.get("previous_requirement_ids") or []),
            # The kept-id rule needs the previous artefacts it checks against.
            **{k: change.get(k) or {} for _, _, k in CHANGE_PROMPTS.values()},
        },
    }


def mode(council: str, change: Mapping[str, Any] | None) -> tuple[Any | None, dict[str, Any] | None]:
    """(change prompt or None, what to record about the mode) for a council run."""
    if change is None:
        return None, None
    prompt = change_prompt(council)
    role, purpose, _ = CHANGE_PROMPTS[council]
    if prompt is None:
        return None, {
            "used": False,
            "reason": (
                f"{role}/{purpose} is not approved (decision 42); the {council} is made "
                "anew, and work packages with new ids are built again"
            ),
        }
    return prompt, {"used": True, "prompt": prompt.ref}


def build_change(
    previous_context: Mapping[str, Any],
    new_requirements: Mapping[str, Any],
    *,
    from_workflow: str,
) -> dict[str, Any] | None:
    """The change a new pipeline carries from the project's previous one, if any."""
    from domain.requirement_versions import diff

    contracts = (previous_context.get("contracts") or {}).get("council") or {}
    if not contracts.get("proposal"):
        return None
    old = previous_context.get("requirements") or {}
    return {
        "from_workflow": from_workflow,
        "diff": diff(old, new_requirements),
        "previous_requirement_ids": sorted(
            str(r.get("id"))
            for section in ("requirements", "non_functional_requirements")
            for r in old.get(section) or []
            if isinstance(r, Mapping) and r.get("id")
        ),
        "previous_architecture": ((previous_context.get("architecture") or {}).get("council") or {}).get("proposal") or {},
        "previous_contracts": contracts["proposal"],
        "previous_work_plan": previous_context.get("work_plan") or {},
    }
