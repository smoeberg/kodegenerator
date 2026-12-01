"""Impact of a requirements change: what it touches downstream (decision 49).

Steps 1 and 2 of the change run (completion plan, "Ændringsløb"): the
difference between the baseline and the new version, carried through the
traceability chain requirement → contract (module, acceptance criterion) →
work package → code and tests. The report is what the board sees before it
approves a change; it says what will have to be redone, not how.

It is deterministic and reads only DOR's own artefacts. A change that adds
a requirement no contract covers yet, or that changes quality requirements,
asks the architecture and contract councils to look again; that is said,
not decided, here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from domain.requirement_versions import diff

#: Package statuses whose code is already on the milestone branch or main.
DELIVERED = {"merged", "integrated"}
#: Package statuses that are still being worked on.
IN_PROGRESS = {"pending", "running", "rework", "rebuild", "stale", "started"}


def _nfr_ids(spec: Mapping[str, Any]) -> set[str]:
    return {
        str(item.get("id"))
        for item in spec.get("non_functional_requirements") or []
        if isinstance(item, Mapping) and item.get("id")
    }


def impact(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    *,
    contracts: Mapping[str, Any] | None = None,
    plan: Mapping[str, Any] | None = None,
    milestone: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The consequences of changing ``old`` into ``new`` for the project's work so far."""
    changes = diff(old, new)
    touched = set(changes["changed"]) | set(changes["removed"])
    modules = list((contracts or {}).get("modules") or [])
    criteria = list((contracts or {}).get("acceptance_criteria") or [])
    packages = list((plan or {}).get("packages") or [])
    states = (milestone or {}).get("packages") or {}

    per_requirement = []
    for rid in sorted(touched | set(changes["added"])):
        kind = (
            "tilføjet" if rid in changes["added"] else "fjernet" if rid in changes["removed"] else "ændret"
        )
        per_requirement.append(
            {
                "requirement": rid,
                "change": kind,
                "modules": sorted(
                    str(m.get("module_id") or m.get("id"))
                    for m in modules
                    if rid in (m.get("requirement_ids") or [])
                ),
                "criteria": sorted(
                    str(c.get("id")) for c in criteria if c.get("requirement_id") == rid
                ),
                "packages": [
                    {
                        "package": str(p["logical_task_id"]),
                        "status": (states.get(str(p["logical_task_id"])) or {}).get("status") or "ikke startet",
                    }
                    for p in packages
                    if rid in (p.get("requirement_ids") or [])
                ],
            }
        )

    touched_packages = {
        pk["package"]: pk["status"]
        for item in per_requirement
        if item["change"] != "tilføjet"
        for pk in item["packages"]
    }
    nfr_changed = bool(_nfr_ids(old) ^ _nfr_ids(new)) or any(
        rid in _nfr_ids(new) | _nfr_ids(old) for rid in changes["changed"]
    )
    uncovered = [i["requirement"] for i in per_requirement if i["change"] == "tilføjet"]
    architecture = bool(uncovered or changes["removed"] or nfr_changed)
    report = {
        "diff": changes,
        "requirements": per_requirement,
        "has_pipeline": contracts is not None,
        "architecture": {
            "review": architecture,
            "why": [
                *(["nye krav, som ingen kontrakt dækker: " + ", ".join(uncovered)] if uncovered else []),
                *(["fjernede krav: " + ", ".join(changes["removed"])] if changes["removed"] else []),
                *(["kvalitetskrav er ændret"] if nfr_changed else []),
            ],
        },
        "contracts": {
            "modules": sorted({m for i in per_requirement for m in i["modules"]}),
            "criteria_to_change": sorted(
                {c for i in per_requirement if i["change"] == "ændret" for c in i["criteria"]}
            ),
            "criteria_to_remove": sorted(
                {c for i in per_requirement if i["change"] == "fjernet" for c in i["criteria"]}
            ),
        },
        "packages": {
            "rebuild": sorted(p for p, s in touched_packages.items() if s in DELIVERED),
            "replan": sorted(p for p, s in touched_packages.items() if s not in DELIVERED),
            "unaffected": sorted(
                str(p["logical_task_id"])
                for p in packages
                if str(p["logical_task_id"]) not in touched_packages
            ),
        },
        "milestone": {
            "id": (milestone or {}).get("milestone_id"),
            "status": (milestone or {}).get("status"),
            # Decision 34 and the change run: a change applies at the next sprint start.
            "applies": "ved næste sprintstart" if (milestone or {}).get("status") == "running" else "ved næste pipeline",
        },
    }
    report["summary"] = summary(report)
    return report


def summary(report: Mapping[str, Any]) -> list[str]:
    """The report in a few sentences for the board."""
    changes = report["diff"]
    lines = [
        f"{len(changes['added'])} krav tilføjet, {len(changes['changed'])} ændret, "
        f"{len(changes['removed'])} fjernet."
    ]
    if not report["has_pipeline"]:
        lines.append("Projektet har endnu ingen kontrakter; ændringen berører kun kravene.")
        return lines
    if report["architecture"]["review"]:
        lines.append("Arkitekturen og kontrakterne skal vurderes igen: " + "; ".join(report["architecture"]["why"]) + ".")
    if report["contracts"]["modules"]:
        lines.append("Berørte moduler: " + ", ".join(report["contracts"]["modules"]) + ".")
    packages = report["packages"]
    if packages["rebuild"]:
        lines.append("Leveret kode skal genkontrolleres eller bygges om: " + ", ".join(packages["rebuild"]) + ".")
    if packages["replan"]:
        lines.append("Pakker, der ikke er leveret, planlægges om: " + ", ".join(packages["replan"]) + ".")
    lines.append(f"{len(packages['unaffected'])} pakker er ikke berørt.")
    lines.append(f"Ændringen træder i kraft {report['milestone']['applies']}.")
    return lines
