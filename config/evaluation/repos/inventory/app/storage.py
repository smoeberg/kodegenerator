"""Stock persisted as JSON: {"levels": {sku: quantity}} (format version 1)."""

import json
from pathlib import Path

from app.stock import Stock


def save(stock: Stock, path: Path) -> None:
    path.write_text(json.dumps({"levels": {s: stock.level(s) for s in stock.skus()}}))


def load(path: Path) -> Stock:
    data = json.loads(path.read_text())
    stock = Stock()
    for sku, quantity in data["levels"].items():
        if quantity > 0:
            stock.receive(sku, quantity)
    return stock
