from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from evoquant.data import parse, synthetic
from evoquant.engine import Config
from evoquant.factor_mining import (
    CATALOG_SCHEMA,
    REPORT_SCHEMA,
    default_mining_catalog,
    enumerate_candidates,
    mine,
    verify_mining,
)
from evoquant.strategy_dsl import ExpressionStrategy


def fixture(drift: str = "0.5", sessions: int = 120):
    rows = ["date,open,close,volume,tradable"]
    price = Decimal(100)
    for i in range(sessions):
        close = price + Decimal(drift)
        rows.append(f"{date(2020, 1, 1) + timedelta(days=i)},{price},{close},100000,1")
        price = close
    return parse(("\n".join(rows) + "\n").encode())


def tiny_catalog():
    return {
        "schema": CATALOG_SCHEMA,
        "factors": [{"kind": "sma_above", "window": 5}, {"kind": "momentum_above", "window": 3, "threshold": 0}],
        "operators": ["and", "or"],
        "max_terms": 2,
        "candidate_budget": 4,
        "training_blocks": 2,
    }


def test_default_mines_new_boolean_structures_and_replays():
    catalog = default_mining_catalog()
    normalized, candidates = enumerate_candidates(catalog)
    assert len(candidates) == 48
    assert len({c.strategy.compiled().identity for c in candidates}) == 48
    assert sum(len(c.atoms) == 1 for c in candidates) == 4
    assert sum(len(c.atoms) == 2 for c in candidates) == 12
    assert sum(len(c.atoms) == 3 for c in candidates) == 32
    assert any("and" in c.strategy.expression and "or" in c.strategy.expression for c in candidates)
    inverted = {**catalog, "factors": list(reversed(catalog["factors"])), "operators": ["or", "and"]}
    assert enumerate_candidates(inverted) == (normalized, candidates)
    result = mine(synthetic(), catalog, source="synthetic")
    assert result["schema"] == REPORT_SCHEMA
    assert result["candidate_count"] == 48
    assert result["training_backtests"] == 192
    assert result["holdout_accessed"] is False
    assert result["automatic_deployment"] is False
    assert len(result["records"]) == 48
    assert verify_mining(synthetic(), result)


def test_positive_training_candidate_and_exact_replay():
    snapshot = fixture()
    config = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    result = mine(snapshot, tiny_catalog(), config)
    assert result["selected_candidate"] in result["eligible_ranking"]
    assert ExpressionStrategy.from_spec(result["selected_spec"]).compiled().identity == result["selected_candidate"]
    assert all(r["eligible"] for r in result["records"])
    assert result["blocks"][0]["last"] < result["blocks"][1]["first"]
    assert verify_mining(snapshot, result)
    changed = deepcopy(result)
    changed["records"][0]["training_blocks"][0]["base"]["fills"] += 1
    assert not verify_mining(snapshot, changed)
    assert not verify_mining(fixture("0.3"), result)


def test_falling_fixture_abstains_instead_of_forced_strategy():
    result = mine(fixture("-0.2"), tiny_catalog(), Config(fee_fixed="0", fee_bps="0", slippage_bps="0"))
    assert not result["eligible_ranking"]
    assert result["selected_candidate"] is None
    assert result["selected_spec"] is None
    assert all(not r["eligible"] for r in result["records"])


def test_atomic_warmup_and_no_future_values():
    _, candidates = enumerate_candidates(default_mining_catalog())
    history = [b.close for b in synthetic().bars]
    for item in candidates:
        strategy = item.strategy.compiled()
        assert strategy.signal(history[: strategy.warmup - 1]) is None
        signal = strategy.signal(history[:100])
        assert signal == strategy.signal(history[:100] + [])  # same completed prefix
        assert type(signal) is bool


@pytest.mark.parametrize(
    "change",
    [
        {"operators": ["eval"]},
        {"operators": ["and", "and"]},
        {"max_terms": True},
        {"candidate_budget": 47},
        {"training_blocks": 1},
        {"factors": [{"kind": "close.__class__", "window": 10}, {"kind": "sma_above", "window": 5}]},
        {"factors": [{"kind": "sma_above", "window": 1}, {"kind": "lag_breakout", "window": 5}]},
        {"factors": [{"kind": "sma_above", "window": True}, {"kind": "lag_breakout", "window": 5}]},
        {"factors": [{"kind": "sma_above", "window": 5}, {"kind": "sma_above", "window": 5}]},
        {"factors": [{"kind": "sma_above", "window": 5}, {"kind": "ema_above", "window": 10}]},
        {"factors": [{"kind": "rsi_below", "window": 5, "threshold": "100"}, {"kind": "ema_above", "window": 10}]},
        {
            "factors": [
                {"kind": "rsi_below", "window": 5, "threshold": "0;print(1)"},
                {"kind": "ema_above", "window": 10},
            ]
        },
    ],
)
def test_mining_catalog_rejects_bad_inputs(change):
    with pytest.raises(ValueError):
        enumerate_candidates({**default_mining_catalog(), **change})


def test_training_only_warmup_guard_and_work_cap():
    with pytest.raises(ValueError, match="warmup"):
        mine(fixture(sessions=40), default_mining_catalog())
    with pytest.raises(ValueError, match="budget"):
        mine(fixture(sessions=20000), {**tiny_catalog(), "candidate_budget": 3})


def test_manifest_config_and_scope_bound():
    snapshot = fixture()
    base = mine(snapshot, tiny_catalog())
    other = mine(snapshot, tiny_catalog(), replace(Config(), fee_fixed="2"))
    assert base["training_scope_sha256"] != other["training_scope_sha256"]
    assert base["training_receipt_sha256"] != other["training_receipt_sha256"]
    assert not verify_mining(snapshot, {**base, "training_scope_sha256": other["training_scope_sha256"]})


@pytest.mark.parametrize("market_name", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_mining_market_contract_replay(market_name):
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(240)[market_name]
    market = parse_market(raw, profile)
    cfg = Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    result = mine(market.snapshot, tiny_catalog(), cfg, source="market_profile", market=market)
    assert result["profile_sha256"] == market.profile_sha256
    assert result["market_data_sha256"] == market.data_sha256
    assert verify_mining(market.snapshot, result, market=market)
    assert not verify_mining(market.snapshot, result)


def test_same_role_alternatives_never_combine_and_mixed_shapes_are_unique():
    cat = tiny_catalog()
    cat["factors"].append({"kind": "ema_above", "window": 10})
    cat["candidate_budget"] = 20
    normalized, candidates = enumerate_candidates(cat)
    assert len(candidates) == 7
    roles = {i: ("trend" if "ma_above" in f["kind"] else "momentum") for i, f in enumerate(normalized["factors"])}
    assert all(len({roles[i] for i in c.atoms}) == len(c.atoms) for c in candidates)
