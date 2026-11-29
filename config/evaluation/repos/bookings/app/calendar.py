"""Room bookings in half-open intervals [start, end) of whole hours."""

from dataclasses import dataclass


class Conflict(Exception):
    pass


@dataclass(frozen=True)
class Booking:
    room: str
    start: int
    end: int
    who: str


class Calendar:
    def __init__(self) -> None:
        self._bookings: list[Booking] = []

    def book(self, room: str, start: int, end: int, who: str) -> Booking:
        if not 0 <= start < end <= 24:
            raise ValueError("hours must satisfy 0 <= start < end <= 24")
        for other in self._bookings:
            # BUG (task bk-bug-overlap): touching bookings are treated as overlapping.
            if other.room == room and start <= other.end and other.start <= end:
                raise Conflict(f"{room} is booked {other.start}-{other.end}")
        booking = Booking(room, start, end, who)
        self._bookings.append(booking)
        return booking

    def bookings(self, room: str) -> list[Booking]:
        return sorted((b for b in self._bookings if b.room == room), key=lambda b: b.start)
