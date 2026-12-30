from decimal import Decimal as D

import pytest

from evoquant.panel_research import exposure_path
from evoquant.protection import TimedProtection, Timing
from evoquant.seconds import replay
from evoquant.studio2 import Studio2


def quotes(rows):
    header = "timestamp_ms,symbol,bid,ask,bid_size,ask_size\n"
    return (
        header + "".join(f"{1700000000000 + t},BTC-USDT,{p},{D(p) + D('.01')},{b},{a}\n" for t, p, b, a in rows)
    ).encode()


def test_exposure_cuts_and_slow_reentry():
    r = Timing()
    for _ in range(25):
        state = r.signal(8, 9, 10, 10)
    assert state["tier"] == "激进" and state["hold_limit"] == 20
    assert r.signal(1, 8, 10, 10)["gross"] == "0"
    for _ in range(4):
        assert r.signal(8, 9, 10, 10)["tier"] == "空仓"
    assert r.signal(8, 9, 10, 10)["hold_limit"] == 3
    assert r.signal(7, 7, 7, 10)["gross"] == "0"
    guard = TimedProtection()
    guard.fill(0, 10, D(100))
    guard.close([D(100)], "d1")
    guard.fill(10, 15, D(101))
    assert guard.sessions == 1
    guard.fill(15, 0, D(101))
    assert guard.sessions == 0


def test_breadth_excludes_current_bar():
    panel = {i: {s: (D(10), D(10 + i)) for s in range(10)} for i in range(40)}
    original = list(exposure_path(panel))
    panel[35] = {}
    changed = list(exposure_path(panel))
    assert changed[:36] == original[:36]
    assert changed[36]["gross"] == "0" and original[36]["gross"] != "0"


def test_delay_depth_and_residual_exit():
    rows = [(0, 100, 10, 1), (1000, 101, 5, 2), (2000, 102, 1, 6), (3000, 101, 1, 3), (4000, 100, 2, 2)]
    r = replay(quotes(rows))
    assert [f["side"] for f in r["fills"]] == ["buy", "sell", "sell"]
    first = r["fills"][0]
    assert D(first["price"]) == D("101.01") and D(first["quantity"]) == 2
    assert all(f["fill_ms"] - f["signal_ms"] >= 1000 for f in r["fills"])
    assert D(r["position"]) == 0 and D(r["fees"]) > 0
    assert replay(quotes(rows[:3]))["pending"] == "sell"


@pytest.mark.parametrize(("b", "a", "seconds"), [(2, 3, 3), (3, 3, 10), (5, 2, 30)])
def test_dynamic_time_exit(b, a, seconds):
    rows = [(0, 100, 10, 1)] + [(1000 * i, 100, b, a) for i in range(1, 35)]
    sale = replay(quotes(rows))["fills"][1]
    assert sale["reason"] == "time_exit" and sale["held_ms"] == (seconds + 1) * 1000


def test_gap_and_invalid_input():
    rows = [(0, 100, 10, 1), (6000, 100, 1, 1), (7000, 100, 1, 1)]
    assert not replay(quotes(rows))["fills"]
    for raw in (
        quotes([(i * 60000, 100, 1, 1) for i in range(3)]),
        quotes(rows[::-1]),
        quotes(rows).replace(b"BTC-USDT", b"600000.SH"),
    ):
        with pytest.raises(ValueError):
            replay(raw)


def test_studio_seconds_and_timing(tmp_path):
    b = Studio2(tmp_path)
    f = tmp_path / "quotes.csv"
    f.write_bytes(quotes([(0, 100, 10, 1), (1000, 100, 10, 10), (2000, 80, 10, 1), (3000, 80, 20, 1)]))
    token = b._tools._register_selection("seconds", "quotes", f)["token"]
    result = b.run_action("seconds", {"quotes": token})
    assert result["ok"], result
    assert result["result"]["data"]["risk_stop"]
    assert (tmp_path / "studio2-managed" / result["result"]["data"]["text_report"]).is_file()
    status = b.run_action("managed", {"tier": "动态择时", "sessions": "20"})
    assert status["ok"], status
    assert status["result"]["data"]["last"]["regime"]["actual_cash"]


def test_us_stock_whole_shares_and_no_forced_last_exit():
    raw = quotes([(0, 585, 100, 10), (1000, 586, 100, 10), (2000, 586, 1, 10)])
    r = replay(raw.replace(b"BTC-USDT", b"AAPL.XNAS"))
    assert r["currency"] == "USD"
    assert D(r["position"]) == 1
    assert r["pending"] == "sell"


def test_timed_exit_remains_during_halt(tmp_path):
    from dataclasses import replace

    from evoquant.portfolio import _simulate, load_portfolio, write_demo

    m, assets, c, cap = load_portfolio(write_demo(tmp_path / "input"))
    m.update(rebalance_every=1, allocation_mode="equal_active")
    rising = []
    for index, asset in enumerate(assets):
        bars = tuple(
            replace(b, open=D(100 + index + i), close=D(100 + index + i), tradable=i != 28)
            for i, b in enumerate(asset.snapshot.bars[:32])
        )
        rising.append(replace(asset, snapshot=replace(asset.snapshot, bars=bars)))
    result = _simulate(m, rising, c, cap, managed="动态择时")
    assert result["curve"][28]["regime"]["exit_pending"]
    assert not result["curve"][28]["regime"]["actual_cash"]
    assert result["curve"][29]["regime"]["actual_cash"]
    assert any(o["reason"] == "halted" and o["decision"] == "time_exit" for o in result["orders"])
