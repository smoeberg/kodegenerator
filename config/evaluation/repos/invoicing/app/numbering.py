"""Invoice numbers: INV-<year>-<sequence>."""


class Numbering:
    def __init__(self, year: int) -> None:
        self.year = year
        self._next = 1

    def next(self) -> str:
        number = f"INV-{self.year}-{self._next:04d}"
        self._next += 1
        return number
