import pytest

from app.calendar import Calendar, Conflict


def test_book_and_list():
    calendar = Calendar()
    calendar.book("R1", 9, 10, "ann")
    calendar.book("R1", 12, 13, "bob")
    assert [b.who for b in calendar.bookings("R1")] == ["ann", "bob"]


def test_overlap_is_refused():
    calendar = Calendar()
    calendar.book("R1", 9, 11, "ann")
    with pytest.raises(Conflict):
        calendar.book("R1", 10, 12, "bob")


def test_hours_are_validated():
    with pytest.raises(ValueError):
        Calendar().book("R1", 5, 5, "ann")
