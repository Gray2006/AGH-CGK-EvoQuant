import pytest

from evoquant.ledger import Order, PaperLedger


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
