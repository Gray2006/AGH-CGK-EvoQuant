from pathlib import Path

import pytest

from evoquant.financial_cognition import read
from evoquant.regime_research import compare
from evoquant.research_brief import answer
from evoquant.research_dispatch import CYCLE, dispatch
from evoquant.studio2 import Studio2

SAMPLE = Path(__file__).parents[1] / "examples/financial_shadow_rollback.json"


def test_delayed_fills_and_stress():
    prices = [100 + 3 * (i % 2) for i in range(502)]
    report = compare(prices, len(prices))
    for row in report["horizons"]:
        assert row["signals"] >= 8
        assert row["stressed_return"] == pytest.approx(1.028 ** row["signals"] - 1)
        assert row["net_return"] > row["stressed_return"]
        for signal in row["first_signals"]:
            assert signal["entry"] == signal["signal"] + 1
            assert signal["exit"] == signal["entry"] + row["horizon"]
        assert row["passive_stressed_return"] == pytest.approx(
            prices[row["passive_exit"]] / prices[row["passive_entry"]] - 1.002
        )
    shocked = prices.copy()
    shocked[403] = 80
    assert compare(shocked, len(prices))["horizons"][0]["stressed_drawdown"] >= 0.2


def test_freeze_invariance_and_sparse_states():
    prices = [100 + 3 * (i % 2) for i in range(502)]
    first = compare(prices, len(prices))
    changed = compare(prices + [95, 80, 90, 70], len(prices))
    assert first["freeze_id"] == changed["freeze_id"]
    for a, b in zip(first["horizons"], changed["horizons"], strict=True):
        for key in ("first_signals", "weights", "volatility_cutoff", "baseline", "support"):
            assert a[key] == b[key]
        assert b["state"] == "volatile" and b["estimate"] is None
        assert all(sum(w.values()) == pytest.approx(1) for w in a["weights"].values())
    flat = compare([100] * 96, 96)
    assert all(row["status"] == "no_signals" for row in flat["horizons"])


def test_scope_and_path_evidence():
    data = read(SAMPLE)
    result = answer(data, "关联商品有哪些？")
    assert result["routing"] == "bigram_nb"
    assert [f["id"] for f in result["citations"]] == ["s1", "s2"]
    assert answer(data, "TEST-B属于哪个行业？")["status"] == "unknown"
    assert answer(data, "近期公告有哪些？")["status"] == "unknown"
    assert answer(data, "走势如何，股价变化怎样？")["citations"][0]["id"] == "p1"
    assert not result["execution_enabled"]


def test_cycle_no_external_labels(tmp_path):
    data = read(SAMPLE)
    for i, row in enumerate(data["bars"]):
        row["close"] = 100 + 2 * (i % 2)
    result = dispatch(CYCLE, data, workspace=tmp_path / "a")
    data["bars"][-1]["close"] = 99
    second = dispatch(CYCLE, data, workspace=tmp_path / "b")
    assert result["ensemble"] == second["ensemble"]
    assert result["ensemble"]["origin"] == data["train_size"]
    assert not Studio2(tmp_path / "ui").trading("live", "status")["ok"]


def test_phase_diagnostics_do_not_select_an_alternative():
    for row in compare([100 + 3 * (i % 2) for i in range(500)], 500)["horizons"]:
        audit = row["gate_audit"]
        assert audit["only_alternatives_signal"] and row["signals"] == 0
        assert audit["primary"]["count"] == row["evaluated"]
        phases = [audit["primary"], *audit["alternatives"]]
        assert sum(p["count"] for p in phases) == 99 - row["horizon"]
        for p in phases:
            assert sum(p[k] for k in ("signal", "below_floor", "below_reference", "sparse")) == p["count"]
    assert all(0 < r["conditional_p"] <= 1 for r in compare([100] * 500, 500)["horizons"])


def test_history_source_selection():
    from datetime import date, timedelta

    from evoquant.public_history import parse

    days = [date(2014, 12, 31) + timedelta(days=i) for i in range(97)]
    stocks = "Date,MSFT,IBM\n" + "".join(f"{d},2,4\n" for d in days)
    fx = "Date,Country,Exchange rate\n" + "".join(f"{d},Canada,3\n{d},Japan,5\n" for d in days)
    assert parse(stocks.encode(), "IBM")[0] == [(str(d), 4) for d in days]
    assert parse(fx.encode(), "USDCAD")[0] == [(str(d), 3) for d in days[1:]]
