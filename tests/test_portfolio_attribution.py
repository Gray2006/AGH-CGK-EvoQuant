import json
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

from evoquant import portfolio_attribution as pa
from evoquant.data import parse
from evoquant.portfolio import portfolio_report, write_demo


def test_exact_money_bridge_includes_overnight_intraday_fee_and_slippage():
    # First day no position; next open buy 2 at 12.01 before close 13;
    # third open sell 1 at 13.99 before close 13, with one still retained.
    raw = b"date,open,close,volume,tradable\n2026-01-01,10,11,100,1\n2026-01-02,12,13,100,1\n2026-01-03,14,13,100,1\n"
    assets = (SimpleNamespace(symbol="a", snapshot=parse(raw)),)
    replay = {
        "curve": [
            {"date": "2026-01-01", "positions": {"a": 0}, "cash_minor": 10000, "equity_minor": 10000},
            {"date": "2026-01-02", "positions": {"a": 2}, "cash_minor": 7595, "equity_minor": 10195},
            {"date": "2026-01-03", "positions": {"a": 1}, "cash_minor": 8990, "equity_minor": 10290},
        ],
        "fills": [
            {
                "date": "2026-01-02",
                "symbol": "a",
                "side": "buy",
                "quantity": 2,
                "price_minor": 1201,
                "fee_minor": 3,
                "slippage_minor": 2,
                "cash_after_minor": 7595,
                "position_after": 2,
            },
            {
                "date": "2026-01-03",
                "symbol": "a",
                "side": "sell",
                "quantity": 1,
                "price_minor": 1399,
                "fee_minor": 4,
                "slippage_minor": 1,
                "cash_after_minor": 8990,
                "position_after": 1,
            },
        ],
        "metrics": {"end_equity_minor": 10290, "fees_minor": 7, "slippage_minor": 3},
    }
    a = pa._attribution(replay, assets, 10000)
    assert a["daily"][1]["components"] == {
        "overnight_minor": 0,
        "intraday_minor": 200,
        "fee_impact_minor": -3,
        "slippage_impact_minor": -2,
        "net_pnl_minor": 195,
    }
    assert a["daily"][2]["components"] == {
        "overnight_minor": 200,
        "intraday_minor": -100,
        "fee_impact_minor": -4,
        "slippage_impact_minor": -1,
        "net_pnl_minor": 95,
    }
    assert a["totals"] == {
        "overnight_minor": 200,
        "intraday_minor": 100,
        "fee_impact_minor": -7,
        "slippage_impact_minor": -3,
        "net_pnl_minor": 290,
    }
    for key in ("cash_minor", "equity_minor"):
        bad = deepcopy(replay)
        bad["curve"][2][key] += 1
        with pytest.raises(ValueError, match="reconcile"):
            pa._attribution(bad, assets, 10000)
    bad = deepcopy(replay)
    bad["fills"][0]["slippage_minor"] = 0
    with pytest.raises(ValueError, match="slippage"):
        pa._attribution(bad, assets, 10000)


def test_drawdown_recovery_and_unrecovered_sessions():
    dates = ["2026-01-01", "2026-01-03", "2026-01-08", "2026-01-09", "2026-01-10"]
    result = pa._drawdown(list(map(D, [120, 60, 100, 120, 119])), dates, D(100))
    assert D(result["maximum_drawdown"]) == D("0.5")
    assert result["maximum_drawdown_window"] == {
        "peak_date": dates[0],
        "trough_date": dates[1],
        "recovery_date": dates[3],
        "sessions_trough_to_recovery": 2,
    }
    assert result["longest_underwater_observed_sessions"] == 2
    assert result["current_underwater_observed_sessions"] == 1
    bad = pa._drawdown(list(map(D, [120, 10])), dates[:2], D(100))
    assert bad["maximum_drawdown_window"]["recovery_date"] is None


def test_undefined_information_ratio_is_not_infinite_or_filled():
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    rows = lambda values: [{"date": d, "equity_minor": v} for d, v in zip(dates, values, strict=True)]
    a = rows([100, 110, 120])
    same = pa._risk(a, a, 100)
    assert D(same["annualized_tracking_error"]) == 0
    assert same["annualized_information_ratio"] is None
    assert same["information_ratio_status"] == "undefined_zero_variance"
    no = pa._risk(a, rows([100, 0, 0]), 100)
    assert no["annualized_information_ratio"] is None
    assert no["information_ratio_status"] == "undefined_incomplete_return_series"
    assert no["relative_wealth_drawdown"] is None


def test_actual_matched_cost_replay_and_month_asset_reconciliation(tmp_path):
    p = write_demo(tmp_path / "demo")
    before = {f.name: f.read_bytes() for f in p.parent.iterdir()}
    baseline = portfolio_report(p)
    r = pa.audit(p)
    assert r["schema"] == pa.SCHEMA and not r["automatic_deployment"]
    for label, keys in (
        ("base", ("base", "equal_hold_benchmark")),
        ("double_cost", ("double_cost", "equal_hold_double_cost")),
    ):
        pair = r["pairs"][label]
        a, b = [baseline["results"][k]["metrics"] for k in keys]
        assert pair["replay_bindings"]["strategy"]["metrics"] == a
        assert pair["replay_bindings"]["benchmark"]["metrics"] == b
        expected = a["end_equity_minor"] - b["end_equity_minor"]
        assert pair["excess_totals_minor"]["net_pnl_minor"] == expected
        assert sum(v["net_pnl_minor"] for v in pair["excess_by_asset_minor"].values()) == expected
        assert sum(m["excess_components_minor"]["net_pnl_minor"] for m in pair["monthly"]) == expected
        assert sum(m["observed_sessions"] for m in pair["monthly"]) == 240
        assert all(
            sum(x["net_pnl_minor"] for x in day["excess_assets_minor"].values())
            == day["excess_components_minor"]["net_pnl_minor"]
            for day in pair["daily"]
        )
        assert -pair["strategy_totals_minor"]["fee_impact_minor"] == a["fees_minor"]
        assert -pair["benchmark_totals_minor"]["slippage_impact_minor"] == b["slippage_minor"]
        assert D(pair["risk"]["strategy_drawdown"]["maximum_drawdown"]) == D(a["max_drawdown"])
    assert pa.verify(p, r)
    assert before == {f.name: f.read_bytes() for f in p.parent.iterdir()}
    r["pairs"]["base"]["excess_totals_minor"]["net_pnl_minor"] += 1
    assert not pa.verify(p, r)


def test_actual_cli_exclusive_report_and_input_tamper(tmp_path):
    p = write_demo(tmp_path / "demo")
    out = tmp_path / "attribution.json"
    assert pa.main(["--manifest", str(p), "--out", str(out)]) == 0
    assert pa.main(["--manifest", str(p), "--verify", str(out)]) == 0
    before = Path(out).read_bytes()
    assert pa.main(["--manifest", str(p), "--out", str(out)]) == 2
    assert before == Path(out).read_bytes()
    m = json.loads(p.read_bytes())
    (p.parent / m["assets"][0]["csv"]).write_text("changed")
    assert pa.main(["--manifest", str(p), "--verify", str(out)]) == 2


def test_active_risk_uses_paired_daily_returns_not_final_equity_difference():
    a = [{"date": f"2026-01-0{i}", "equity_minor": value} for i, value in enumerate([110, 99, 99], 1)]
    b = [{"date": r["date"], "equity_minor": 100} for r in a]
    result = pa._risk(a, b, 100)
    assert D(result["daily_active_return_mean"]) == 0
    assert D(result["annualized_tracking_error"]) == D("0.1") * D(252).sqrt()
    assert D(result["annualized_information_ratio"]) == 0
    assert [D(d["active_daily_return_difference"]) for d in result["curve"]] == [D("0.1"), D("-0.1"), D(0)]
    assert D(result["curve"][-1]["cumulative_return_difference"]) == D("-0.01")


def test_studio2_attribution_route_exact_replay(tmp_path):
    from evoquant.studio2 import Studio2

    app = Studio2(tmp_path)
    run = app.run_action("portfolio", {})
    assert run["ok"], run
    ident = run["result"]["data"]["path"]
    result = app.run_action("portfolio-attribution", {"run": ident})
    assert result["ok"], result
    assert result["result"]["rows"]
    assert "净超额（分）" in result["result"]["rows"][0]
    path = tmp_path / "studio2-managed" / result["result"]["data"]["path"]
    token = app._tools._register_selection("portfolio-attribution", "attribution_report", path)["token"]
    replay = app.run_action("portfolio-attribution", {"run": ident, "attribution_report": token})
    assert replay["ok"] and replay["result"]["data"]["verified"]
    assert (tmp_path / "studio2-managed" / replay["result"]["data"]["path"]).read_bytes() == path.read_bytes()
