from decimal import Decimal

import pytest

from app.invoice import Invoice, money
from app.numbering import Numbering


def test_subtotal_and_total():
    invoice = Invoice("INV-2026-0001", "Acme")
    invoice.add_line("Hours", 2, "100.00")
    assert invoice.subtotal() == Decimal("200.00")
    assert invoice.total() == Decimal("250.00")


def test_quantity_must_be_positive():
    with pytest.raises(ValueError):
        Invoice("x", "y").add_line("a", 0, "1")


def test_numbering_is_sequential():
    numbering = Numbering(2026)
    assert [numbering.next(), numbering.next()] == ["INV-2026-0001", "INV-2026-0002"]


def test_money():
    assert money(Decimal("1.005")) == "1.01"
