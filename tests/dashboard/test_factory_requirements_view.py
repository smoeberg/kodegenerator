"""Fabrik → Krav: pure view functions (decision 49)."""

from dashboard.factory_requirements_view import diff_text, version_rows


def test_versions_are_named_for_the_board() -> None:
    rows = version_rows(
        [
            {"version": 2, "status": "submitted", "ready": True, "based_on": 1, "created_by": "carol", "fingerprint": "a" * 64},
            {"version": 1, "status": "approved", "ready": True, "created_by": "carol", "decided_by": "alice", "fingerprint": "b" * 64},
        ]
    )
    assert [r["status"] for r in rows] == ["venter på styregruppen", "baseline"]
    assert rows[0]["bygger på"] == 1 and rows[1]["afgjort af"] == "alice"
    assert rows[0]["fingeraftryk"] == "a" * 12


def test_the_change_says_which_requirements_it_touches() -> None:
    assert diff_text({"added": ["REG-02"], "changed": ["REG-01"], "removed": []}) == "tilføjet: REG-02 · ændret: REG-01"
    assert diff_text({"added": [], "changed": [], "removed": []}) == "ingen krav ændret"
    assert diff_text(None) == ""


def test_change_requests_show_their_source_and_outcome() -> None:
    from dashboard.factory_requirements_view import request_rows

    rows = request_rows(
        [
            {"request_id": "CR-2", "title": "x", "source": "redmine", "external_ref": "900", "status": "in_version",
             "requirement_version": 3, "requested_by": "redmine:Søren", "decision_note": "Taget ind i kravversion 3"},
            {"request_id": "CR-1", "title": "y", "source": "dor", "external_ref": None, "status": "rejected",
             "requested_by": "carol", "decision_note": "uden for scope"},
        ]
    )
    assert rows[0]["kilde"] == "Redmine #900" and rows[0]["status"] == "i kravversion 3"
    assert rows[1]["kilde"] == "DOR" and rows[1]["beslutning"] == "uden for scope"


def test_the_impact_is_listed_per_requirement() -> None:
    from dashboard.factory_requirements_view import impact_rows

    rows = impact_rows(
        {"requirements": [{"requirement": "REG-02", "change": "ændret", "modules": ["rules"], "criteria": ["AC-REG-02-1"],
                           "packages": [{"package": "T0", "status": "merged"}]}]}
    )
    assert rows == [{"krav": "REG-02", "ændring": "ændret", "moduler": "rules", "kriterier": "AC-REG-02-1", "pakker": "T0 (merged)"}]
