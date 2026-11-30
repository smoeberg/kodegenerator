from app.report import report
from app.stock import Stock
from app.storage import load, save


def test_receive_and_pick():
    stock = Stock()
    stock.receive("A", 5)
    stock.pick("A", 2)
    assert stock.level("A") == 3


def test_report_is_sorted():
    stock = Stock()
    stock.receive("B", 1)
    stock.receive("A", 2)
    assert report(stock) == "A: 2\nB: 1"


def test_round_trip(tmp_path):
    stock = Stock()
    stock.receive("A", 4)
    save(stock, tmp_path / "s.json")
    assert load(tmp_path / "s.json").level("A") == 4
