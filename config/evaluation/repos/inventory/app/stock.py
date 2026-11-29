"""Stock levels per SKU."""


class OutOfStock(Exception):
    pass


class Stock:
    def __init__(self) -> None:
        self._levels: dict[str, int] = {}

    def receive(self, sku: str, quantity: int) -> None:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        self._levels[sku] = self._levels.get(sku, 0) + quantity

    def pick(self, sku: str, quantity: int) -> None:
        available = self._levels.get(sku, 0)
        # BUG (task stk-bug-negative): picking more than available is allowed.
        self._levels[sku] = available - quantity

    def level(self, sku: str) -> int:
        return self._levels.get(sku, 0)

    def skus(self) -> list[str]:
        return sorted(self._levels)
