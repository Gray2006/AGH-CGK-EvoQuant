from decimal import Decimal

import pytest

from evoquant.data import synthetic
from evoquant.robustness import block_summary, paired_excess, plateau
from evoquant.strategy_research import GRID_SCHEMA, ROBUST_SCHEMA, candidates, expression_study, verify_expression

GRID = {"schema": GRID_SCHEMA, "expression": "close > sma(p_period)", "parameters": {"p_period": [5, 10, 20]}}


def trials(variants, returns, fail=()):
    return [
        {
            "candidate": v.compiled().identity,
            "base": {"net_return": str(r), "max_drawdown": "0.02"},
            "double_cost": {"net_return": str(r)},
            "eligible": i not in fail,
        }
        for i, (v, r) in enumerate(zip(variants, returns, strict=True))
    ]


@pytest.mark.parametrize(
    "returns,fail,expected",
    [
        (["0.04", "0.05", "0.03"], (), 1),
        (["0.01", "0.20", "0.01"], (), None),
        (["0.04", "0.05", "0.03"], (0,), None),
    ],
)
def test_plateau_rejects_spike_boundary_and_failed_neighbour(returns, fail, expected):
    g, v = candidates(GRID)
    selected, records = plateau(g, v, trials(v, returns, fail))
    assert selected == expected
    assert "incomplete_neighbourhood" in records[0]["reasons"]
    assert "incomplete_neighbourhood" in records[2]["reasons"]


def test_multidimensional_neighbourhood():
    grid = {
        "schema": GRID_SCHEMA,
        "expression": "close > sma(p_period) and momentum(p_mom) > 0",
        "parameters": {"p_period": [5, 10, 20], "p_mom": [2, 3, 4]},
    }
    g, v = candidates(grid)
    selected, records = plateau(g, v, trials(v, ["0.02"] * 9))
    assert selected == 4 and len(records[4]["neighbours"]) == 4
    assert sum(r["eligible"] for r in records) == 1


def test_two_values_no_interior():
    g, v = candidates({**GRID, "parameters": {"p_period": [5, 10]}})
    assert plateau(g, v, trials(v, ["0.01", "0.02"]))[0] is None


def test_paired_daily_returns_include_cash_and_first_day():
    a = {"curve": [{"date": "1", "equity": "100"}, {"date": "2", "equity": "110"}]}
    b = {"curve": [{"date": "1", "equity": "100"}, {"date": "2", "equity": "105"}]}
    rows = paired_excess(a, b, "100")
    assert [Decimal(r["excess"]) for r in rows] == [Decimal(0), Decimal("0.05")]
    b["curve"][1]["date"] = "3"
    with pytest.raises(ValueError):
        paired_excess(a, b, "100")


def test_block_summary_no_cross_fold_or_inference():
    rows = [{"excess": "0.01"}] * 39
    result = block_summary([rows] * 4)
    assert result["complete_blocks"] == 12 and result["discarded_tail_sessions"] == 36
    assert result["mean_block_daily_excess"] == "0.01" and result["inference"] is False
    assert block_summary([rows] * 3)["status"] == "insufficient_block_evidence"
    assert block_summary([None])["status"] == "undefined_equity_return"


def test_robust_study_replay_and_cash_fallback():
    snap = synthetic()
    grid = {**GRID, "parameters": {"p_period": [5, 10]}}
    report = expression_study(snap, grid, source="synthetic", robust=True)
    assert report["schema"] == ROBUST_SCHEMA
    assert all(f["selected_candidate"] is None for f in report["folds"])
    assert report["robust_protocol"]["paired_block_evidence"]["base"]["status"] == "insufficient_block_evidence"
    assert verify_expression(snap, report)
    report["folds"][0]["plateau"][0]["eligible"] = True
    assert not verify_expression(snap, report)


def test_cli_robust(tmp_path):
    import json

    from evoquant.cli import main

    path = tmp_path / "grid.json"
    path.write_text(json.dumps(GRID))
    out = tmp_path / "result.json"
    assert main(["strategy-study", "--grid", str(path), "--out", str(out), "--robust"]) == 0
    assert main(["verify-strategy", str(out)]) == 0


def test_holdout_perturbation_cannot_change_training_plateau():
    from dataclasses import replace

    from evoquant.data import Snapshot
    from evoquant.report import digest

    snap = synthetic()
    original = expression_study(snap, GRID, robust=True)
    bars = list(snap.bars)
    start = original["folds"][0]["test_start"]
    bars[start:] = [replace(b, close=b.close * Decimal("1.01")) for b in bars[start:]]
    altered = Snapshot(tuple(bars), digest(b"altered holdout"), b"")
    changed = expression_study(altered, GRID, robust=True)
    assert changed["folds"][0]["plateau"] == original["folds"][0]["plateau"]
    assert changed["folds"][0]["selected_candidate"] == original["folds"][0]["selected_candidate"]
    assert (
        changed["folds"][0]["paired_daily_excess_vs_trend20"] != original["folds"][0]["paired_daily_excess_vs_trend20"]
    )


@pytest.mark.parametrize("market_name", ["US_EQUITY", "CN_A", "HK_EQUITY", "CRYPTO_SPOT"])
def test_profile_robust_replay(market_name):
    from evoquant.engine import Config
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(240)[market_name]
    market = parse_market(raw, profile)
    c = Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    result = expression_study(market.snapshot, GRID, c, source="market_profile", market=market, robust=True)
    assert result["market_profile"]["market"] == market_name
    assert verify_expression(market.snapshot, result, market)


def test_complete_plateau_selected_in_known_monotone_fixture():
    from dataclasses import replace

    from evoquant.data import Snapshot
    from evoquant.engine import Config
    from evoquant.report import digest

    snap = synthetic()
    bars = tuple(
        replace(b, open=Decimal(100) + Decimal(i) / 100, close=Decimal(100) + Decimal(i + 1) / 100)
        for i, b in enumerate(snap.bars)
    )
    market = Snapshot(bars, digest(b"monotone test fixture"), b"")
    cfg = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    result = expression_study(market, GRID, cfg, min_train=80, test_size=30, robust=True)
    assert len(result["folds"]) == 5
    assert all(f["selected_candidate"] == result["candidates"][1]["bound_expression_sha256"] for f in result["folds"])
    evidence = result["robust_protocol"]["paired_block_evidence"]["base"]
    assert evidence["status"] == "descriptive_only" and evidence["complete_blocks"] == 15
    assert verify_expression(market, result)
