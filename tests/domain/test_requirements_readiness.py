"""The requirements validator (decision 49): good specs pass, bad ones are stopped."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from domain.requirements_readiness import VALIDATOR_VERSION, assess

GOOD = {
    "project_name": "booking",
    "project_description": "Booking af medarbejdere",
    "scope": ["Oprette og se bookinger"],
    "out_of_scope": ["Fakturering"],
    "actors": [{"id": "planner", "description": "Planlægger"}],
    "requirements": [
        {
            "id": "K-014",
            "priority": "must",
            "description": "Systemet afviser en booking, der overlapper en eksisterende booking.",
            "acceptance_criteria": [
                "AC-K-014-1: En booking 10.30-11.30 afvises, når medarbejderen er booket 10-11",
            ],
        }
    ],
    "non_functional_requirements": [{"id": "NFR-01", "description": "Svartid under 500 ms ved 50 brugere"}],
    "assumptions": [{"id": "A-01", "statement": "Én tidszone", "requires_confirmation": True, "confirmed": "2026-12-01"}],
    "open_questions": [],
}


def codes(result, kind="blocking"):
    return sorted((f["code"], f["ref"]) for f in result[kind])


def broken(change):
    spec = copy.deepcopy(GOOD)
    change(spec)
    return assess(spec)


def test_a_complete_spec_is_ready_and_the_result_is_stamped() -> None:
    result = assess(GOOD)
    assert result["ready"] and result["blocking"] == [] and result["warnings"] == []
    assert result["validator"] == "kravvalidator" and result["validator_version"] == VALIDATOR_VERSION
    assert len(result["requirements_fingerprint"]) == 64


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda s: s.pop("scope"), ("missing_section", "scope")),
        (lambda s: s.pop("out_of_scope"), ("missing_section", "out_of_scope")),
        (lambda s: s.pop("actors"), ("missing_section", "actors")),
        (lambda s: s.update(requirements=[]), ("missing_section", "requirements")),
        (lambda s: s["requirements"][0].update(acceptance_criteria=[]), ("no_acceptance_criteria", "K-014")),
        (lambda s: s["requirements"][0].update(acceptance_criteria=["virker"]), ("criterion_without_id", "K-014")),
        (lambda s: s["requirements"][0].update(description=""), ("requirement_incomplete", "K-014")),
        (lambda s: s["non_functional_requirements"][0].update(id="K-014"), ("duplicate_id", "K-014")),
        (
            lambda s: s["requirements"][0]["acceptance_criteria"].append(s["requirements"][0]["acceptance_criteria"][0]),
            ("duplicate_id", "AC-K-014-1"),
        ),
        (lambda s: s["assumptions"][0].pop("confirmed"), ("assumption_unconfirmed", "A-01")),
        (lambda s: s["assumptions"][0].pop("requires_confirmation"), ("assumption_undecided", "A-01")),
        (lambda s: s.update(open_questions=["Hvem må se kundedata?"]), ("question_unstructured", "open_questions")),
        (lambda s: s.update(open_questions=[{"id": "Q-1", "question": "Adgang?"}]), ("question_open", "Q-1")),
        (
            lambda s: s.update(open_questions=[{"id": "Q-1", "question": "Sprog?", "blocking": False}]),
            ("question_deferral_incomplete", "Q-1"),
        ),
    ],
)
def test_each_missing_piece_blocks_approval(change, expected) -> None:
    result = broken(change)
    assert not result["ready"]
    assert expected in codes(result)


def test_a_deferred_question_with_a_reason_does_not_block() -> None:
    result = broken(
        lambda s: s.update(
            open_questions=[
                {
                    "id": "Q-2",
                    "question": "Skal en senere version have flere sprog?",
                    "blocking": False,
                    "affects": "senere version",
                    "owner": "styregruppen",
                    "deferred_reason": "uden for første versions scope",
                }
            ]
        )
    )
    assert result["ready"] and ("question_deferred", "Q-2") in codes(result, "notes")


def test_a_number_does_not_make_any_vague_word_measurable() -> None:
    """Review 1 Dec: 'sikkert inden for 2 sekunder' must still be flagged."""
    result = broken(lambda s: s["requirements"][0].update(description="Systemet skal være sikkert inden for 2 sekunder"))
    assert "sikkert" in next(f for f in result["warnings"] if f["code"] == "vague_wording")["message"]
    unit_less = broken(lambda s: s["requirements"][0].update(description="Søgningen er hurtig i version 2"))
    assert "hurtig" in next(f for f in unit_less["warnings"] if f["code"] == "vague_wording")["message"]


def test_unresolved_markers_block_but_ordinary_words_do_not() -> None:
    assert ("requirement_unresolved", "K-014") in codes(broken(lambda s: s["requirements"][0].update(description="Regel TBD")))
    assert broken(lambda s: s["requirements"][0].update(description="Opret en todo i listen"))["ready"]


def test_leaving_out_quality_requirements_is_a_recorded_decision() -> None:
    assert ("no_quality_requirements", "non_functional_requirements") in codes(broken(lambda s: s.pop("non_functional_requirements")))
    waived = broken(
        lambda s: s.update(
            non_functional_requirements=[],
            quality_requirements_waived={"reason": "lokalt værktøj uden brugere", "decided_by": "styregruppen"},
        )
    )
    assert waived["ready"] and ("quality_requirements_waived", "non_functional_requirements") in codes(waived, "notes")
    half = broken(lambda s: s.update(non_functional_requirements=[], quality_requirements_waived={"reason": "x"}))
    assert not half["ready"]


def test_all_ids_share_one_namespace_criteria_included() -> None:
    clash = broken(lambda s: s["assumptions"][0].update(id="AC-K-014-1"))
    assert ("duplicate_id", "AC-K-014-1") in codes(clash)


def test_vague_words_are_warnings_unless_measured() -> None:
    result = broken(lambda s: s["requirements"][0].update(description="Søgningen skal være hurtig og nem"))
    assert result["ready"]
    warning = next(f for f in result["warnings"] if f["code"] == "vague_wording")
    assert "hurtig" in warning["message"] and "nem" in warning["message"]
    measured = broken(lambda s: s["requirements"][0].update(description="Søgningen er hurtig: under 200 ms"))
    assert not [f for f in measured["warnings"] if f["code"] == "vague_wording"]


def test_a_status_in_the_document_is_not_an_approval() -> None:
    result = broken(lambda s: s.update(status="approved"))
    assert ("status_ignored", "status") in codes(result, "notes")
    assert broken(lambda s: s.update(status="approved", scope=[]))["ready"] is False


def test_the_reference_spec_is_a_case_not_the_answer() -> None:
    """Recorded, not required: if the husregel spec stops passing, look at why."""
    spec = yaml.safe_load(Path("docs/plan/kravspec/husregel-register.yaml").read_text(encoding="utf-8"))
    result = assess(spec)
    assert result["ready"], result["blocking"]
    assert {f["code"] for f in result["notes"]} == {"status_ignored", "no_data_section"}


def test_nonsense_is_blocked_not_crashed() -> None:
    assert assess("just text")["ready"] is False
    assert assess({})["ready"] is False
