"""The requirements validator: is a requirements spec ready for the board?

Decided by the board on 1 December 2026 (decision 49). Before the board can
approve the requirements gate, the spec must be *ready for approval*: the
minimum sections are there, every requirement has identified acceptance
criteria, ids are unique, and nothing blocking is left open. What it checks
is structure, references and the formal conditions for approval; whether a
business statement is true is not something a rule can tell, and the
semantic review (ambiguity, contradiction) is a separate role.

Readiness is not approval. The approval is the board's recorded decision on
the requirements gate, bound to the spec's fingerprint; a ``status:
approved`` written in the YAML is ignored. Implementation starts only on a
spec that was ready and approved in that exact version.

The result is a review artefact: blocking findings, warnings and notes, each
with a code, the id it concerns and a message, stamped with the spec's
fingerprint and the validator's version.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from domain.requirements_provenance import requirements_fingerprint

VALIDATOR = "kravvalidator"
VALIDATOR_VERSION = 1
SECTIONS_WITH_IDS = (
    "requirements",
    "non_functional_requirements",
    "constraints",
    "actors",
    "assumptions",
    "decisions",
    "open_questions",
)
_CRITERION = re.compile(r"^\s*(AC-[A-Za-z0-9._-]+)\s*:\s*\S")
# Words that usually hide an unmeasured quality. A spec without them can still
# be ambiguous; they are warnings for the board, never a proof of quality.
VAGUE = (
    "hurtig", "hurtigt", "langsom", "nem", "nemt", "let", "enkel", "enkelt",
    "brugervenlig", "intuitiv", "sikker", "sikkert", "robust", "fleksibel",
    "effektiv", "effektivt", "stabil", "skalerbar", "moderne", "passende",
    "rimelig", "rimeligt", "tilstrækkelig", "optimal", "evt", "osv", "etc",
    "m.m", "og/eller", "fast", "easy", "simple", "user-friendly", "secure",
    "flexible", "efficient", "scalable", "intuitive", "appropriate",
    "reasonable", "tbd", "todo",
)
_VAGUE = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(w) for w in VAGUE) + r")(?![\w-])", re.IGNORECASE
)


def _finding(code: str, ref: str, message: str) -> dict[str, str]:
    return {"code": code, "ref": ref, "message": message}


def _items(spec: Mapping[str, Any], section: str) -> list[Any]:
    value = spec.get(section)
    return list(value) if isinstance(value, list) else []


def _vague(text: str) -> list[str]:
    """Vague words in a text that gives no number to measure them by."""
    if re.search(r"\d", text):
        return []
    return sorted({m.group(1).lower() for m in _VAGUE.finditer(text)})


def assess(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Assess a requirements spec; ``ready`` is True only without blocking findings."""
    blocking: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    notes: list[dict[str, str]] = []

    if not isinstance(spec, Mapping):
        blocking.append(_finding("spec_invalid", "-", "Kravspec'en er ikke et dokument med felter."))
        return _result({}, blocking, warnings, notes)

    # The minimum a builder needs: what, for whom, why, and where it ends.
    if not str(spec.get("project_name") or "").strip():
        blocking.append(_finding("missing_section", "project_name", "Projektet har intet navn."))
    if not str(spec.get("project_description") or spec.get("purpose") or "").strip():
        blocking.append(_finding("missing_section", "purpose", "Formål eller projektbeskrivelse mangler."))
    if not _items(spec, "scope"):
        blocking.append(_finding("missing_section", "scope", "Scope mangler: hvad skal denne version indeholde?"))
    if not isinstance(spec.get("out_of_scope"), list):
        blocking.append(_finding(
            "missing_section", "out_of_scope",
            "Afgrænsning mangler: hvad er udenfor? En tom liste er et gyldigt svar.",
        ))
    actors = _items(spec, "actors")
    if not actors:
        blocking.append(_finding("missing_section", "actors", "Brugere og roller mangler."))

    # Every id is unique across the spec, so every later artefact can point at one.
    ids: list[str] = []
    for section in SECTIONS_WITH_IDS:
        for item in _items(spec, section):
            if isinstance(item, Mapping) and item.get("id"):
                ids.append(str(item["id"]))
            elif section != "open_questions" or isinstance(item, Mapping):
                blocking.append(_finding("missing_id", section, f"Et punkt i {section} har intet id."))
    for duplicate in sorted(k for k, n in Counter(ids).items() if n > 1):
        blocking.append(_finding("duplicate_id", duplicate, f"Id'et {duplicate} er brugt mere end én gang."))

    requirements = _items(spec, "requirements")
    if not requirements:
        blocking.append(_finding("missing_section", "requirements", "Der er ingen krav."))
    criteria: list[str] = []
    for item in requirements:
        if not isinstance(item, Mapping):
            continue
        rid = str(item.get("id") or "?")
        description = str(item.get("description") or "").strip()
        if not description:
            blocking.append(_finding("requirement_incomplete", rid, "Kravet har ingen beskrivelse."))
        found = list(item.get("acceptance_criteria") or [])
        if not found:
            blocking.append(_finding("no_acceptance_criteria", rid, "Kravet har ingen acceptkriterier."))
        for criterion in found:
            match = _CRITERION.match(str(criterion))
            if not match:
                blocking.append(_finding(
                    "criterion_without_id", rid,
                    f"Et acceptkriterium har ikke et id som «AC-{rid}-1: …»: {str(criterion)[:80]}",
                ))
                continue
            criteria.append(match.group(1))
        if not item.get("priority"):
            warnings.append(_finding("no_priority", rid, "Kravet har ingen prioritet (must, should, could)."))
        words = sorted({w for text in [description, *map(str, found)] for w in _vague(text)})
        if words:
            warnings.append(_finding(
                "vague_wording", rid,
                "Ord uden målbart mål: " + ", ".join(words) + ". Gør dem målbare, eller tag stilling til dem.",
            ))
    for duplicate in sorted(k for k, n in Counter(criteria).items() if n > 1):
        blocking.append(_finding("duplicate_id", duplicate, f"Acceptkriteriet {duplicate} findes mere end én gang."))

    nfrs = _items(spec, "non_functional_requirements")
    if not nfrs:
        warnings.append(_finding(
            "no_quality_requirements", "non_functional_requirements",
            "Ingen kvalitetskrav (sikkerhed, svartider, drift). Er det et bevidst valg?",
        ))
    for item in nfrs:
        if isinstance(item, Mapping):
            words = _vague(str(item.get("description") or ""))
            if words:
                warnings.append(_finding(
                    "vague_wording", str(item.get("id") or "?"),
                    "Ord uden målbart mål: " + ", ".join(words) + ".",
                ))

    # Assumptions: each must say whether it needs confirmation, and be confirmed if so.
    for item in _items(spec, "assumptions"):
        if not isinstance(item, Mapping):
            continue
        aid = str(item.get("id") or "?")
        if "requires_confirmation" not in item:
            blocking.append(_finding(
                "assumption_undecided", aid,
                "Det står ikke, om antagelsen skal bekræftes (requires_confirmation).",
            ))
        elif item.get("requires_confirmation") and not item.get("confirmed"):
            blocking.append(_finding("assumption_unconfirmed", aid, "Antagelsen skal bekræftes og er det ikke."))

    # Open questions: none may block the version to be approved. A question set
    # aside must say what it affects, who owns it and why it can wait.
    for item in _items(spec, "open_questions"):
        if not isinstance(item, Mapping):
            blocking.append(_finding(
                "question_unstructured", "open_questions",
                f"Et åbent spørgsmål er kun tekst: {str(item)[:80]}",
            ))
            continue
        qid = str(item.get("id") or "?")
        if item.get("blocking") is not False:
            blocking.append(_finding(
                "question_open", qid,
                "Spørgsmålet er åbent og blokerer (sæt blocking: false kun med begrundelse).",
            ))
            continue
        missing = [k for k in ("affects", "owner", "deferred_reason") if not item.get(k)]
        if missing:
            blocking.append(_finding(
                "question_deferral_incomplete", qid,
                "Et udskudt spørgsmål skal have " + ", ".join(missing) + ".",
            ))
        else:
            notes.append(_finding(
                "question_deferred", qid,
                f"Udskudt: {item.get('deferred_reason')} (ansvarlig: {item.get('owner')}).",
            ))

    if str(spec.get("status") or "").lower() == "approved":
        notes.append(_finding(
            "status_ignored", "status",
            "«status: approved» i dokumentet bruges ikke; godkendelsen er styregruppens beslutning i DOR.",
        ))
    if not spec.get("data"):
        notes.append(_finding(
            "no_data_section", "data",
            "Ingen sektion om data (hvad lagres, er noget følsomt?).",
        ))
    return _result(spec, blocking, warnings, notes)


def _result(spec: Any, blocking: list, warnings: list, notes: list) -> dict[str, Any]:
    try:
        fingerprint = requirements_fingerprint(spec) if spec else None
    except Exception:  # noqa: BLE001 - an unhashable spec is already blocked
        fingerprint = None
    return {
        "validator": VALIDATOR,
        "validator_version": VALIDATOR_VERSION,
        "requirements_fingerprint": fingerprint,
        "ready": not blocking,
        "blocking": blocking,
        "warnings": warnings,
        "notes": notes,
    }


class RequirementsNotReady(ValueError):
    """The board cannot approve a spec that is not ready for approval."""

    def __init__(self, result: Mapping[str, Any]) -> None:
        self.result = dict(result)
        first = "; ".join(f"{f['ref']}: {f['message']}" for f in result["blocking"][:5])
        more = len(result["blocking"]) - 5
        super().__init__(
            f"Kravspec'en er ikke klar til godkendelse ({len(result['blocking'])} blokeringer): "
            + first
            + (f"; og {more} til" if more > 0 else "")
        )
