"""Plain-text stock report."""

from app.stock import Stock


def report(stock: Stock) -> str:
    return "\n".join(f"{sku}: {stock.level(sku)}" for sku in stock.skus())
