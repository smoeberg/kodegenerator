"""Requirement versions of a DOR project: the rules (decision 49).

A project's requirements live as numbered versions. The life of a version:

    draft ──submit──▶ submitted ──approve──▶ approved ──(next approved)──▶ superseded
      ▲                  │
      └────reopen────────┘──reject──▶ rejected

* A **draft** may be changed. Whether it is *ready for approval* is the
  requirements validator's answer, recomputed on every change.
* **Submitting** asks the board to decide; the spec is frozen from then on.
* The board **approves** only a version the validator finds ready; it becomes
  the project's **baseline**, and the previous baseline is superseded. An
  approved version is never changed: a change is a new version based on it.
* There is at most one open version (draft or submitted) per project.

A pipeline is started on the project's baseline (``start_pipeline``), so
implementation always builds on an approved, unchanged version.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DRAFT = "draft"
SUBMITTED = "submitted"
APPROVED = "approved"
SUPERSEDED = "superseded"
REJECTED = "rejected"
OPEN = (DRAFT, SUBMITTED)
SOURCES = ("upload", "clarification", "change_request")


class RequirementVersionError(ValueError):
    pass


def _by_id(spec: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    items: dict[str, Mapping[str, Any]] = {}
    for section in ("requirements", "non_functional_requirements"):
        for item in spec.get(section) or []:
            if isinstance(item, Mapping) and item.get("id"):
                items[str(item["id"])] = item
    return items


def diff(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, list[str]]:
    """Which requirement ids were added, changed or removed; step 1 of a change."""
    before, after = _by_id(old or {}), _by_id(new)
    return {
        "added": sorted(set(after) - set(before)),
        "changed": sorted(k for k in set(after) & set(before) if after[k] != before[k]),
        "removed": sorted(set(before) - set(after)),
    }
