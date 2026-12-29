from dataclasses import replace
from decimal import Decimal as D

import pytest

from evoquant.data import parse, synthetic
from evoquant.engine import Config, Strategy, run

HEADER = "date,open,close,volume,tradable\n"


def sample(*rows):
    return parse((HEADER + "\n".join(f"2020-01-{i + 1:02d},{row}" for i, row in enumerate(rows)) + "\n").encode())


BASE = Config(
    initial_cash="1000",
    fee_fixed="1",
    fee_bps="0",
    slippage_bps="0",
    max_allocation="0.11",
    max_drawdown="0.2",
    max_volume_fraction="1",
)


def test_hand_calculated_ledger():
    snap = sample("9,9,100,1", "9,10,100,1", "10,9,100,1", "11,11,100,1")
    out = run(snap, BASE, Strategy("trend", 2))
    buy, sell = out["fills"]
    assert (buy["side"], buy["shares"], buy["price"], buy["cash_after"]) == ("buy", 10, "10", "899.00")
    assert (sell["side"], sell["shares"], sell["price"], sell["cash_after"]) == ("sell", 10, "11", "1008.00")
    assert out["metrics"]["net_pnl"] == "8.00"
    assert out["metrics"]["end_shares"] == 0
    assert out["metrics"]["fees"] == "2.00"


def test_future_price_and_volume_do_not_change_orders_in_prefix():
    a = sample("9,9,100,1", "9,10,100,1", "10,9,100,1", "11,11,100,1", "12,12,100,1")
    b = sample("9,9,100,1", "9,10,100,1", "10,9,100,1", "11,11,100,1", "500,500,2,1")
    x, y = (run(s, BASE, Strategy("trend", 2)) for s in (a, b))
    assert x["curve"][:4] == y["curve"][:4]
    for key in ("orders", "fills"):
        assert [r for r in x[key] if r["date"] <= "2020-01-04"] == [r for r in y[key] if r["date"] <= "2020-01-04"]
    assert all(r["signal_date"] < r["date"] for r in x["fills"])


def test_current_volume_and_close_are_not_visible_at_open():
    a = sample("9,9,100,1", "9,10,100,1", "10,9,1,1")
    b = sample("9,9,100,1", "9,10,100,1", "10,99,999999,1")
    a, b = (run(s, BASE, Strategy("trend", 2)) for s in (a, b))
    assert a["orders"] == b["orders"]
    assert a["fills"] == b["fills"]


def test_participation_and_halt():
    snap = sample("10,10,30,1", "10,10,0,0", "10,10,30,1", "10,10,30,1")
    cfg = replace(BASE, max_volume_fraction="0.10")
    result = run(snap, cfg, Strategy("hold", 2))
    assert [o["reason"] for o in result["orders"]] == ["halted", "participation_limit", "partial"]
    assert result["fills"][0]["shares"] == 3


def test_hard_drawdown_stop_persists():
    snap = sample("10,10,100,1", "10,10,100,1", "1,1,100,1", "10,10,100,1")
    cfg = replace(BASE, max_allocation="0.9", max_drawdown="0.1")
    result = run(snap, cfg, Strategy("hold", 2))
    assert result["curve"][2]["risk_stopped"]
    assert result["curve"][-1]["risk_stopped"]
    assert result["metrics"]["end_shares"] == 0
    assert [f["side"] for f in result["fills"]] == ["buy", "sell"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("initial_cash", "0"),
        ("initial_cash", "10.0001"),
        ("initial_cash", "NaN"),
        ("fee_fixed", "-1"),
        ("fee_fixed", "0.001"),
        ("fee_bps", "1001"),
        ("slippage_bps", "1001"),
        ("max_allocation", "1.01"),
        ("max_drawdown", "0"),
        ("max_volume_fraction", "0"),
        ("max_allocation", 1),
    ],
)
def test_bad_config(field, value):
    with pytest.raises(ValueError):
        run(synthetic(), replace(BASE, **{field: value}))


@pytest.mark.parametrize("strategy", [Strategy("live"), Strategy("trend", 1), Strategy("trend", True)])
def test_bad_strategy(strategy):
    with pytest.raises(ValueError):
        run(synthetic(), BASE, strategy)


def test_zero_cash_and_no_short_or_leverage():
    for kind in ("cash", "hold", "trend"):
        result = run(synthetic(), Config(), Strategy(kind, 10))
        for row in result["curve"]:
            assert D(row["cash"]) >= 0
            assert row["shares"] >= 0
            assert (D(row["cash"]) + D(row["close"]) * row["shares"]).quantize(D("0.01")) == D(row["equity"])
        for f in result["fills"]:
            assert D(f["cash_after"]) >= 0
            assert f["shares_after"] >= 0
        if kind == "cash":
            assert result["metrics"]["end_equity"] == "10000.00"
            assert result["fills"] == []
