"""Single-currency paper ledger. Amounts in minor units, quantities in whole lots."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
    symbol: str
    side: str
    lots: int
    limit: int
    fee: int


def _check(value: int, minimum: int = 0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"expected integer >= {minimum}")


class PaperLedger:
    """One shared session clock. Fixed fee per full fill. No borrowing or shorting."""

    def __init__(self, currency: str, cash: int):
        _check(cash, 1)
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("missing currency")
        self.currency = currency
        self._cash = cash
        self._positions: dict[str, int] = {}
        self._orders: dict[str, Order] = {}
        self._seen: set[str] = set()
        self._pending: dict[int, int] = {}
        self._session = 0

    @property
    def frozen(self) -> int:
        return sum(o.limit * o.lots + o.fee for o in self._orders.values() if o.side == "buy")

    @property
    def available(self) -> int:
        return self._cash - self.frozen

    @property
    def unsettled(self) -> int:
        return sum(self._pending.values())

    def holdings(self, symbol: str) -> int:
        return self._positions.get(symbol, 0)

    def sellable(self, symbol: str) -> int:
        reserved = sum(o.lots for o in self._orders.values() if o.symbol == symbol and o.side == "sell")
        return self.holdings(symbol) - reserved

    def submit(self, order_id: str, order: Order):
        if not isinstance(order_id, str) or not order_id.strip() or order_id in self._seen:
            raise ValueError("missing or duplicate order ID")
        if not isinstance(order.symbol, str) or not order.symbol.strip() or order.side not in ("buy", "sell"):
            raise ValueError("invalid instrument or side")
        _check(order.lots, 1)
        _check(order.limit, 1)
        _check(order.fee)
        if order.side == "buy":
            if order.limit * order.lots + order.fee > self.available:
                raise ValueError("insufficient settled cash")
        elif order.lots > self.sellable(order.symbol) or order.limit * order.lots < order.fee:
            raise ValueError("insufficient sellable holdings or proceeds")
        self._orders[order_id] = order
        self._seen.add(order_id)

    def cancel(self, order_id: str):
        del self._orders[order_id]

    def fill(self, order_id: str, price: int, *, cash_delay: int = 0):
        """Apply an externally simulated full execution at the supplied price per lot."""
        _check(price, 1)
        _check(cash_delay)
        order = self._orders[order_id]
        qty = self.holdings(order.symbol)
        if order.side == "buy":
            if price > order.limit or cash_delay:
                raise ValueError("invalid buy execution")
            self._cash -= price * order.lots + order.fee
            self._positions[order.symbol] = qty + order.lots
        else:
            if price < order.limit:
                raise ValueError("below sell limit")
            proceeds = price * order.lots - order.fee
            if cash_delay:
                due = self._session + cash_delay
                self._pending[due] = self._pending.get(due, 0) + proceeds
            else:
                self._cash += proceeds
            self._positions[order.symbol] = qty - order.lots
        del self._orders[order_id]

    def advance(self):
        self._session += 1
        self._cash += self._pending.pop(self._session, 0)

    def equity(self, marks: dict[str, int]) -> int:
        total = self._cash + self.unsettled
        for symbol, lots in self._positions.items():
            if lots:
                _check(marks[symbol], 1)
                total += lots * marks[symbol]
        return total
