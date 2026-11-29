"""Invoices with lines and Danish VAT."""

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

VAT_RATE = Decimal("0.25")


@dataclass
class Line:
    description: str
    quantity: int
    unit_price: Decimal


@dataclass
class Invoice:
    number: str
    customer: str
    lines: list[Line] = field(default_factory=list)

    def add_line(self, description: str, quantity: int, unit_price: str) -> None:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        self.lines.append(Line(description, quantity, Decimal(unit_price)))

    def subtotal(self) -> Decimal:
        return sum((line.quantity * line.unit_price for line in self.lines), Decimal("0"))

    def vat(self) -> Decimal:
        # BUG (task inv-bug-rounding): VAT is truncated, not rounded to øre.
        return (self.subtotal() * VAT_RATE).quantize(Decimal("0.01"), rounding="ROUND_DOWN")

    def total(self) -> Decimal:
        return self.subtotal() + self.vat()


def money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"
