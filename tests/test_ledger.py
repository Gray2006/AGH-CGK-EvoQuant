import pytest

from evoquant.ledger import AShareLedger, Order, PaperLedger, ShareSession


def test_shared_capital_and_cancel():
    book = PaperLedger("USD", 1000)
    book.submit("a", Order("A", "buy", 2, 400, 10))
    assert (book.available, book.frozen, book.equity({})) == (190, 810, 1000)
    with pytest.raises(ValueError):
        book.submit("b", Order("B", "buy", 1, 190, 1))
    with pytest.raises(ValueError):
        book.fill("a", 401)
    assert book.frozen == 810
    book.fill("a", 390)
    assert book.available == 210
    book.submit("b", Order("B", "buy", 1, 209, 1))
    book.cancel("b")
    assert book.available == 210
    with pytest.raises(ValueError):
        book.submit("b", Order("B", "buy", 1, 209, 1))
    book.submit("c", Order("B", "buy", 1, 209, 1))
    book.fill("c", 209)
    assert book.equity({"A": 390, "B": 209}) == 989


def test_no_double_sale_or_early_reuse():
    book = PaperLedger("USD", 1000)
    book.submit("a", Order("A", "buy", 2, 500, 0))
    book.fill("a", 500)
    book.submit("b", Order("A", "sell", 2, 550, 5))
    assert book.sellable("A") == 0
    with pytest.raises(ValueError):
        book.submit("c", Order("A", "sell", 1, 550, 0))
    book.fill("b", 560, cash_delay=2)
    assert book.equity({}) == book.unsettled == 1115
    book.advance()
    with pytest.raises(ValueError):
        book.submit("d", Order("B", "buy", 1, 100, 0))
    book.advance()
    book.advance()
    assert book.available == 1115 and book.unsettled == 0


@pytest.mark.parametrize("lots", [-1, 0, 1.5, True])
def test_bad_quantity(lots):
    book = PaperLedger("USD", 1000)
    with pytest.raises(ValueError):
        book.submit("a", Order("A", "buy", lots, 1, 0))
    assert book.available == 1000


def test_mainland_inventory_and_expiry():
    book = AShareLedger(500000)
    rules = {"600036.SH": ShareSession(900, 1100)}
    book.set_session(rules)
    buy = Order("600036.SH", "buy", 100, 1000, 500)
    sell = Order("600036.SH", "sell", 100, 1000, 500)
    book.submit("first", buy)
    book.fill("first", 1000)
    with pytest.raises(ValueError):
        book.submit("too-early", sell)
    book.submit("expired", buy)
    book.advance()
    assert book.frozen == 0 and book.available == 399500
    with pytest.raises(ValueError):
        book.submit("missing", sell)
    book.set_session(rules)
    book.submit("second", buy)
    book.fill("second", 1000)
    assert book.sellable(buy.symbol) == 100
    book.submit("exit", sell)
    assert book.sellable(buy.symbol) == 0
    book.fill("exit", 1050)
    assert book.holdings(buy.symbol) == 100 and book.available == 403500


def test_mainland_limits_and_halt():
    book = AShareLedger(500000)
    book.set_session({"A": ShareSession(900, 1100), "B": ShareSession(900, 1100, False, False)})
    for symbol, qty, price in [("A", 99, 1000), ("A", 100, 1101), ("B", 100, 1000)]:
        with pytest.raises(ValueError):
            book.submit("id", Order(symbol, "buy", qty, price, 0))
    book.submit("id", Order("A", "buy", 100, 1000, 0))
    with pytest.raises(ValueError):
        book.fill("id", 899)
    assert book.frozen == 100000
