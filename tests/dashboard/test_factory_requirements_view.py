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
