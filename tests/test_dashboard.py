"""Presentation summaries must agree with actual independently verified outputs."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from evoquant import desktop_service as svc
from evoquant.dashboard import backtest_snapshot, portfolio_snapshot
from evoquant.engine import Config


def test_generic_dashboard_never_invents_market_or_currency(tmp_path):
    result = svc.backtest(tmp_path, None, None, Config(), 20)
    item = backtest_snapshot(result)
    end = result["results"]["trend"]["curve"][-1]
    assert item.market == "GENERIC" and item.currency == "未声明" and "人工" in item.source
    assert item.equity == D(end["equity"]) == item.cash + item.holdings
    assert item.available == item.cash
    assert item.drawdown == D(result["results"]["trend"]["metrics"]["max_drawdown"])
    assert item.series[0][1][-1][1] == D(result["results"]["trend"]["metrics"]["net_return"])
    assert item == backtest_snapshot(svc.reopen(result["path"]))
    with pytest.raises(ValueError, match="已复验"):
        backtest_snapshot(dict(result, verified=False))


def test_market_identity_and_available_cash(tmp_path):
    svc.invoke("market-demo", "--out", tmp_path / "markets", "--sessions", 120)
    source = tmp_path / "markets" / "CN_A"
    cfg = replace(Config(), initial_cash="1000000")
    result = svc.backtest(tmp_path / "runs", source / "market.csv", source / "profile.json", cfg, 20)
    item = backtest_snapshot(result)
    end = result["results"]["trend"]["curve"][-1]
    assert (item.market, item.currency) == ("CN_A", "CNY")
    assert item.available == D(end["available_cash"])
    assert item.source == "人工规则及行情"
    assert item == backtest_snapshot(svc.reopen(result["path"]))
    assert len(item.series) == 1  # do not invent a benchmark


def test_portfolio_summary_reconciles_real_report_and_rejects_study(tmp_path):
    output = svc.portfolio_experiment(tmp_path, None, study=False)
    snap = portfolio_snapshot(output)
    result = output["report"]["results"]["base"]
    end = result["curve"][-1]
    assert snap.market == "PORTFOLIO" and snap.currency == "USD"
    assert snap.equity == D(end["equity_minor"]) / 100
    assert snap.cash + snap.holdings == snap.equity
    assert snap.exposure == D(end["gross"])
    assert snap.single_limit == D(output["report"]["manifest"]["max_asset_weight"])
    assert snap.concentration == max(map(D, end["weights"].values()))
    assert all(row[2] is None for row in snap.rows)
    assert snap == portfolio_snapshot(svc.reopen_portfolio(output["path"]))
    with pytest.raises(ValueError, match="单一账户"):
        portfolio_snapshot(dict(output, report={"folds": []}))
    with pytest.raises(ValueError, match="已复验"):
        portfolio_snapshot(dict(output, verified=False))
