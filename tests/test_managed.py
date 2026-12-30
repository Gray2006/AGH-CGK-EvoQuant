import sqlite3
from contextlib import closing
from decimal import Decimal as D

import pytest

from evoquant.data import parse, synthetic
from evoquant.engine import Config, Strategy, run
from evoquant.managed import advance
from evoquant.portfolio import write_demo
from evoquant.protection import TIERS, Regime
from evoquant.studio2 import Studio2


@pytest.mark.parametrize("tier", TIERS)
def test_managed_restart_and_frozen_limits(tmp_path, tier):
    manifest = write_demo(tmp_path / "data")
    db = tmp_path / "a.sqlite"
    args = {"single_limit": "0.09", "gross_limit": "0.32", "stop_limit": "0.05"}
    advance(manifest, db, tier, 75, **args)
    result = advance(manifest, db, tier, 165, **args)
    full = advance(manifest, tmp_path / "other.sqlite", tier, 240, **args)
    assert result["head"] == full["head"] and result["metrics"] == full["metrics"]
    assert advance(manifest, db, tier, 0, **args)["advanced"] == 0
    assert result["metrics"]["post_buy_cap_breach_fills"] == 0
    assert D(result["last"]["regime"]["single"]) <= D("0.09")
    assert D(result["last"]["regime"]["gross"]) <= D("0.32")
    with pytest.raises(ValueError, match="独立"):
        advance(manifest, db, tier, 10)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE days SET payload='tampered' WHERE seq=10")
        conn.commit()
    with pytest.raises(ValueError, match="拒绝"):
        advance(manifest, db, tier, 0, **args)


def test_tier_slow_increase_fast_cut():
    r = Regime()
    prices = {"a": [D(200 + i) for i in range(25)]}
    for _ in range(4):
        assert r.before_open(prices, D(0))["tier"] == "保守"
    assert r.before_open(prices, D(0))["tier"] == "均衡"
    assert r.before_open(prices, D("0.07"))["tier"] == "防御"


def test_buffered_exit_waits_for_next_open_and_survives_halt():
    prices = [100, 101, 103, 104, 121, 110, 110, 110, 110, 110]
    rows = ["date,open,close,volume,tradable"]
    for i, close in enumerate(prices):
        opening = prices[max(0, i - 1)]
        rows.append(f"2020-01-{i + 1:02d},{opening},{close}," + ("0,0" if i == 6 else "10000,1"))
    snap = parse(("\n".join(rows) + "\n").encode())
    result = run(snap, Config(), Strategy("buffered", 3))
    exits = [o for o in result["orders"] if o["decision"] == "trailing_profit"]
    assert exits[0]["reason"] == "halted"
    assert exits[0]["date"] == "2020-01-07" and exits[1]["filled"] == 0
    assert exits[-1]["filled"] > 0
    assert {o["protection"]["trigger_day"] for o in exits} == {"2020-01-06"}
    assert result["curve"][-1]["shares"] == 0


def test_buffered_reduces_churn_on_artificial_sample():
    s = synthetic()
    assert run(s, Config(), Strategy("buffered"))["metrics"]["fills"] < run(s)["metrics"]["fills"]


def test_desktop_managed_account(tmp_path):
    b = Studio2(tmp_path)
    r = b.run_action("managed", {"tier": "动态", "sessions": "64"})
    assert r["ok"], r
    assert r["result"]["data"]["completed"] == 64
    assert not b.run_action("managed", {"tier": "激进"})["ok"]
