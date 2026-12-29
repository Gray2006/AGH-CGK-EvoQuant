import json
from dataclasses import replace
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.data import FIELDS, parse, synthetic
from evoquant.engine import Config, Strategy, run
from evoquant.market import mechanism_fixtures, parse_market
from evoquant.strategy_dsl import SCHEMA, ExpressionStrategy
from evoquant.strategy_research import GRID_SCHEMA, expression_report, expression_study, read_object, verify_expression

D = Decimal


def spec(expression, params=None):
    return {"schema": SCHEMA, "expression": expression, "parameters": params or {}}


def strategy(expression, params=None):
    return ExpressionStrategy.from_spec(spec(expression, params))


def grid(expression="close > sma(p_period)", values=None):
    return {"schema": GRID_SCHEMA, "expression": expression, "parameters": {"p_period": values or [5, 10, 20]}}


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('x')",
        "close.__class__ == 1",
        "close[1] > 0",
        "future(2) > 0",
        "sma(-1) > close",
        "close > sma(121)",
        "close > sma(close)",
        "close > sma(2.5)",
        "close > sma(n=5)",
        "close > 1e5",
        "close > float('nan')",
        "close > 0 and True",
        "close",
        "1 < 2",
        "1 < close < 100",
        "close > (lambda: 5)()",
        "close > [x for x in (1,2)]",
        "close > 5; print(1)",
        "close > 0\nand close > 1",
        "close > unknown",
        "not " * 20 + "close > 2",
    ],
)
def test_rejects_non_whitelisted_expression(expression):
    with pytest.raises(ValueError):
        strategy(expression)


@pytest.mark.parametrize(
    ("expression", "history", "expected"),
    [
        ("sma(3) == 2", [1, 2, 3], True),
        ("ema(3) == 2.25", [1, 2, 3], True),
        ("momentum(2) == 2", [1, 2, 3], True),
        ("lag(2) == 1", [1, 2, 3], True),
        ("rsi(2) == 100", [1, 2, 3], True),
        ("rsi(2) == 50", [3, 3, 3], True),
        ("rsi(2) == 0", [3, 2, 1], True),
        ("volatility(2) == 0", [1, 2, 4], True),
        ("volatility(2) == 0.5", [1, 2, 2], True),
        ("close > sma(3) and momentum(2) > 0", [1, 2, 3], True),
        ("not (close > sma(3))", [1, 2, 3], False),
    ],
)
def test_indicator_values(expression, history, expected):
    s = strategy(expression)
    assert s.compiled().signal(list(map(D, history))) is expected


def test_parameters_are_bound_immutable_and_canonically_deduplicated():
    a = strategy("close > sma(p_period)", {"p_period": 10})
    b = strategy("close > sma(10.0)")
    assert a.compiled().identity == b.compiled().identity
    assert a.parameters == (("p_period", "10"),)
    with pytest.raises(ValueError):
        strategy("close > 0", {"p_unused": 1})
    with pytest.raises(ValueError):
        strategy("close > p_value", {"p_value": True})
    with pytest.raises(ValueError):
        strategy("close > p_value", {"p_value": "NaN"})
    with pytest.raises(ValueError):
        strategy("close > p_value", {"bad": 1})
    with pytest.raises(ValueError):
        strategy("close > sma(p_period)", {"p_period": "12.5"})


def test_all_branches_warm_up_and_no_early_negation():
    s = strategy("close > 0 or not (rsi(20) > 0)")
    assert s.compiled().warmup == 21
    assert s.compiled().signal([D(100)] * 20) is None
    r = expression_report(synthetic(), s, source="synthetic")
    assert all(not x["ready"] and x["target"] == "warmup" for x in r["signals"][:20])
    assert r["signals"][20]["ready"]
    assert r["result"]["fills"][0]["signal_date"] == r["signals"][20]["date"]
    assert r["result"]["fills"][0]["date"] == r["signals"][21]["date"]


def changed_after(snapshot, cut):
    rows = [",".join(FIELDS)]
    for i, b in enumerate(snapshot.bars):
        row = b if i < cut else replace(b, open=b.open + D(50), close=b.close + D(50))
        rows.append(f"{row.day},{row.open},{row.close},{row.volume},{int(row.tradable)}")
    return parse(("\n".join(rows) + "\n").encode())


def test_prefix_invariance_and_existing_trend_contract():
    snapshot = synthetic()
    s = strategy("close > sma(20)")
    simple = run(snapshot, Config(), Strategy("trend", 20))
    expr = expression_report(snapshot, s, source="synthetic")
    for field in ("curve", "orders", "fills", "metrics"):
        assert simple[field] == expr["result"][field]
    changed = changed_after(snapshot, 90)
    new = expression_report(changed, s)
    assert expr["signals"][:90] == new["signals"][:90]
    assert expr["result"]["curve"][:90] == new["result"]["curve"][:90]
    cutoff = str(snapshot.bars[89].day)
    for field in ("orders", "fills"):
        assert [x for x in expr["result"][field] if x["date"] <= cutoff] == [
            x for x in new["result"][field] if x["date"] <= cutoff
        ]


def test_grid_training_selection_is_independent_of_future_holdout():
    snapshot = synthetic()
    first = expression_study(snapshot, grid())
    assert verify_expression(snapshot, first)
    fold = first["folds"][0]
    assert fold["test_start"] > fold["train_end"]
    second = expression_study(changed_after(snapshot, fold["test_start"]), grid())
    assert fold["training_trials"] == second["folds"][0]["training_trials"]
    assert fold["selected_candidate"] == second["folds"][0]["selected_candidate"]
    assert len(first["folds"]) == 2
    assert first["training_trials"] == 2 * 3 * len(first["folds"])
    assert not first["automatic_deployment"] and first["model_tokens"] == 0


def test_no_fills_is_ineligible_and_grid_is_bounded():
    s = synthetic()
    empty = expression_study(s, grid("close > sma(p_period) and close < 0"))
    assert all(f["selected_candidate"] is None for f in empty["folds"])
    with pytest.raises(ValueError, match="duplicate"):
        expression_study(s, grid(values=[5, "5.0"]))
    with pytest.raises(ValueError, match="16"):
        expression_study(s, grid(values=list(range(2, 19))))
    with pytest.raises(ValueError, match="warmup"):
        expression_study(s, grid(values=[10, 120]))
    with pytest.raises(ValueError, match="nonoverlapping"):
        expression_study(s, grid(), min_train=200, test_size=60)


@pytest.mark.parametrize("market_name", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_profile_uses_exact_market_limits_and_separate_schema(market_name):
    profile, raw = mechanism_fixtures(240)[market_name]
    market = parse_market(raw, profile)
    c = Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    result = expression_report(market.snapshot, strategy("close > sma(5)"), c, source="market_profile", market=market)
    assert verify_expression(market.snapshot, result, market)
    assert all(f["signal_close_at_declared"] < f["execution_open_at"] for f in result["result"]["fills"])
    assert result["market_profile"]["market"] == market_name
    study = expression_study(market.snapshot, grid(), c, source="market_profile", market=market)
    assert len(study["folds"]) == 2
    assert verify_expression(market.snapshot, study, market)


def test_cli_replay_tamper_no_overwrite_and_duplicate_object_keys(tmp_path):
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(spec("close > sma(5)")))
    out = tmp_path / "run.json"
    assert main(["strategy-backtest", "--spec", str(p), "--out", str(out)]) == 0
    before = out.read_bytes()
    assert main(["verify-strategy", str(out)]) == 0
    assert main(["strategy-backtest", "--spec", str(p), "--out", str(out)]) == 2
    assert out.read_bytes() == before
    obj = json.loads(before)
    obj["signals"][0]["target"] = "long"
    out.write_text(json.dumps(obj))
    assert main(["verify-strategy", str(out)]) == 2
    p.write_text('{"schema":"evoquant.expression/1","schema":"duplicate"}')
    with pytest.raises(ValueError, match="duplicate"):
        read_object(p)


def test_work_budget_refuses_large_research(monkeypatch):
    import evoquant.strategy_research as research

    monkeypatch.setattr(research, "MAX_FACTOR_WORK", 1)
    with pytest.raises(ValueError, match="work budget"):
        expression_study(synthetic(), grid())


def test_short_input_reports_insufficient_warmup_for_execution():
    source = synthetic()
    small = parse(("\n".join(source.raw.decode().splitlines()[:4]) + "\n").encode())
    report = expression_report(small, strategy("close > sma(20)"))
    assert report["research_status"] == "insufficient_warmup_for_execution"
    assert report["ready_sessions"] == 0 and report["result"]["metrics"]["fills"] == 0


def test_factor_trace_includes_all_ready_indicators_even_when_short_circuit():
    s = strategy("close > 0 or rsi(2) < 0")
    assert s.compiled().evaluate([D(1), D(2)], include_factors=True) == (None, {})
    signal, factors = s.compiled().evaluate([D(1), D(2), D(3)], include_factors=True)
    assert signal is True
    assert factors == {"close": "3", "rsi(2)": "100"}
    report = expression_report(synthetic(), s)
    assert report["signals"][0]["factors"] == {}
    assert report["signals"][2]["factors"]["rsi(2)"] == "100"
    report["signals"][2]["factors"]["rsi(2)"] = "0"
    assert not verify_expression(synthetic(), report)
