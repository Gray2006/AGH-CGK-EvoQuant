from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from evoquant.cli import main
from evoquant.engine import Config, Strategy, money
from evoquant.market import FIELDS, market_report, mechanism_fixtures, parse_market, verify_market


def profile(market="US_EQUITY", **kw):
    base = mechanism_fixtures()[market][0]
    return replace(base, **kw)


def fixture(p, records):
    rows = [",".join(FIELDS)]
    for i, record in enumerate(records):
        opening, closing, volume, tradable, buy, sell, low, high = record
        day = date(2020, 1, 1) + timedelta(days=i)
        rows.append(
            f"{p.market},{p.instrument},{p.currency},{day},{day}T01:00:00Z,{day}T06:00:00Z,"
            f"{opening},{closing},{volume},{tradable},{buy},{sell},{'bounded' if low else 'unbounded'},{low},{high}"
        )
    return ("\n".join(rows) + "\n").encode()


def row(op, cl, volume="100000", tradable=1, buy=1, sell=1, lo="", hi=""):
    return op, cl, volume, tradable, buy, sell, lo, hi


@pytest.mark.parametrize("market", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_four_distinct_declared_market_fixtures_share_engine(market):
    p, raw = mechanism_fixtures()[market]
    d = parse_market(raw, p)
    config = replace(Config(), initial_cash="1000000", fee_fixed=p.fixed_fee, fee_bps="0")
    result = market_report(d, config)
    assert result["automatic_deployment"] is False
    assert result["model_calls"] == 0
    assert result["result"]["fills"]
    assert result["result"]["metrics"]["annual_sessions"] == p.annual_sessions
    for f in result["result"]["fills"]:
        assert D(f["asset_quantity"]) == D(p.quantity_step) * f["execution_units"]
        assert D(f["price"]) % D(p.price_tick) == 0
        assert D(f["gross"]) == money(D(f["asset_quantity"]) * D(f["price"]))
        rate = D(p.buy_fee_bps if f["side"] == "buy" else p.sell_fee_bps)
        assert money(D(p.fixed_fee) + D(f["gross"]) * rate / 10000) == D(f["fee"])
        assert D(f["available_cash_after"]) + D(f["unsettled_cash_after"]) == D(f["cash_after"])
        assert D(f["available_cash_after"]) >= 0
        assert f["signal_known_at"] < f["execution_open_at"]
    assert verify_market(d, result)


def test_tampered_or_cross_market_identity_is_rejected():
    p, raw = mechanism_fixtures()["CN_A"]
    q, _ = mechanism_fixtures()["US_EQUITY"]
    with pytest.raises(ValueError, match="market, instrument or currency"):
        parse_market(raw, q)
    d = parse_market(raw, p)
    report = market_report(d)
    changed = parse_market(raw, replace(p, rule_source="alternate independently declared version"))
    assert not verify_market(changed, report)
    report["result"]["metrics"]["fees"] = "999"
    assert not verify_market(d, report)


@pytest.mark.parametrize(
    "mutation",
    [
        {"market": "FUTURES"},
        {"price_basis": "adjusted"},
        {"effective_to": "2019-12-31"},
        {"quantity_step": "0"},
        {"cash_release_sessions": -1},
        {"annual_sessions": 0},
        {"price_tick": "0.03"},
        {"buy_fee_bps": "1001"},
    ],
)
def test_bad_profiles_fail_closed(mutation):
    p, raw = mechanism_fixtures()["CN_A"]
    with pytest.raises(ValueError):
        parse_market(raw, replace(p, **mutation))


def test_missing_or_noncausal_timestamps_and_state_rejected():
    p = profile()
    raw = fixture(p, [row("10", "10"), row("10", "10")])
    for changed in (
        raw.replace(b"2020-01-02T01:00:00Z", b"2020-01-01T06:00:00Z"),
        raw.replace(b"2020-01-02T01:00:00Z", b"2020-01-02"),
        raw.replace(b",100000,1,1,1,unbounded,,", b",100000,1,,1,unbounded,,"),
        raw.replace(b",unbounded,,", b",unknown,,"),
        raw.replace(b",unbounded,,", b",bounded,,"),
        raw.replace(b",10,10,", b",10.001,10,"),
    ):
        with pytest.raises(ValueError):
            parse_market(changed, p)


def test_known_open_block_and_price_tick_band():
    p = profile()
    raw = fixture(p, [row("10", "10"), row("10", "10", buy=0), row("10", "10", lo="9", hi="10"), row("10", "10")])
    cfg = replace(Config(), fee_fixed=p.fixed_fee, fee_bps="0", slippage_bps="20")
    r = market_report(parse_market(raw, p), cfg, Strategy("hold", 2))["result"]
    assert [o["reason"] for o in r["orders"]][:2] == ["market_side_blocked", "execution_price_outside_band"]
    assert len(r["fills"]) == 1
    assert r["fills"][0]["price"] == "10.02"


def test_settlement_cash_is_counted_in_equity_but_cannot_be_reinvested_early():
    p = profile(fixed_fee="0", buy_fee_bps="0", sell_fee_bps="0", cash_release_sessions=2)
    raw = fixture(p, [row("9", "9"), row("9", "10"), row("10", "9"), row("11", "11"), row("10", "12"), row("12", "13")])
    cfg = replace(
        Config(),
        initial_cash="1000",
        fee_fixed="0",
        fee_bps="0",
        slippage_bps="0",
        max_allocation="1",
        max_volume_fraction="1",
    )
    out = market_report(parse_market(raw, p), cfg, Strategy("trend", 2))["result"]
    assert out["fills"][0]["asset_quantity"] == "100"
    sell = out["fills"][1]
    assert sell["side"] == "sell" and sell["cash_after"] == "1100.00"
    assert sell["available_cash_after"] == "0.00"
    assert sell["unsettled_cash_after"] == "1100.00"
    assert out["curve"][3]["equity"] == "1100.00"
    assert out["curve"][4]["available_cash"] == "0.00"
    assert out["orders"][2]["reason"] == "cash_or_exposure_limit"
    assert out["fills"][-1]["date"] == "2020-01-06"
    assert D(out["fills"][-1]["available_cash_after"]) >= 0


def test_crypto_fractional_quantity_and_minimum_notional():
    p = profile(
        "CRYPTO_SPOT",
        quantity_step="0.001",
        price_tick="0.0001",
        fixed_fee="0",
        buy_fee_bps="0",
        sell_fee_bps="0",
        min_order_value="1",
    )
    raw = fixture(
        p,
        [
            row("0.001", "0.001", volume="100"),
            row("0.001", "0.001", volume="100000"),
            row("0.001", "0.001", volume="100000"),
        ],
    )
    cfg = replace(Config(), initial_cash="10", fee_fixed="0", fee_bps="0", slippage_bps="0", max_volume_fraction="1")
    out = market_report(parse_market(raw, p), cfg, Strategy("hold", 2))["result"]
    assert out["orders"][0]["reason"] == "below_minimum_notional"
    assert out["fills"][0]["date"] == "2020-01-03"
    assert D(out["fills"][0]["asset_quantity"]) % D("0.001") == 0
    assert D(out["fills"][0]["gross"]) >= 1


def test_cli_market_demo_and_verify(tmp_path, capsys):
    out = tmp_path / "markets"
    assert main(["market-demo", "--out", str(out)]) == 0
    assert "SYNTHETIC_SIMULATION" in capsys.readouterr().out
    for name in mechanism_fixtures():
        root = out / name
        assert (
            main(
                [
                    "verify-market",
                    str(root / "report.json"),
                    "--profile",
                    str(root / "profile.json"),
                    "--csv",
                    str(root / "market.csv"),
                ]
            )
            == 0
        )
        assert "VERIFIED" in capsys.readouterr().out
    assert main(["market-demo", "--out", str(out)]) == 2


@pytest.mark.parametrize("market", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_same_rolling_core_uses_market_policy_and_side_cost_stress(market):
    from evoquant.walkforward import market_walkforward, verify_market_walkforward

    p, raw = mechanism_fixtures(240)[market]
    d = parse_market(raw, p)
    config = replace(Config(), initial_cash="1000000", fee_fixed=p.fixed_fee, fee_bps="0")
    result = market_walkforward(d, config=config)
    assert result["schema"] == "evoquant.market-walkforward/1"
    assert result["profile_sha256"] == d.profile_sha256
    assert result["stress_side_fees"] == {"buy_fee_bps": "10", "sell_fee_bps": "16"}
    assert result["training_trials"] == 8 and result["test_backtests"] == 16
    for fold in result["folds"]:
        assert fold["test"]["base"]["metrics"]["candidate"]["annual_sessions"] == p.annual_sessions
        assert fold["train_last"] < fold["test_first"]
    assert verify_market_walkforward(d, result)
    altered = parse_market(raw, replace(p, rule_source="alternate version"))
    assert not verify_market_walkforward(altered, result)


def v2_profile(**kwargs):
    from dataclasses import asdict

    from evoquant.market import MarketProfileV2

    values = asdict(profile(fixed_fee="0", buy_fee_bps="0", sell_fee_bps="0", cash_release_sessions=0))
    values["schema"] = "evoquant.market-profile/2"
    defaults = {
        "min_buy_quantity": "200",
        "min_sell_quantity": "200",
        "max_order_quantity": "300",
        "allow_full_exit_below_minimum": True,
    }
    return MarketProfileV2(**values, **(defaults | kwargs))


def test_minimum_size_and_increment_are_distinct():
    p = v2_profile()
    raw = fixture(p, [row("10", "10"), row("10", "10"), row("10", "10")])
    low = replace(Config(), initial_cash="1000", fee_fixed="0", fee_bps="0", slippage_bps="0", max_volume_fraction="1")
    out = market_report(parse_market(raw, p), low, Strategy("hold", 2))["result"]
    assert out["fills"] == []
    assert out["orders"][0]["reason"] == "below_minimum_quantity"
    high = replace(low, initial_cash="10000")
    out = market_report(parse_market(raw, p), high, Strategy("hold", 2))["result"]
    assert all(200 <= int(f["asset_quantity"]) <= 300 for f in out["fills"])
    with pytest.raises(ValueError):
        parse_market(raw, replace(p, min_buy_quantity="200.5"))
    with pytest.raises(ValueError):
        parse_market(raw, replace(p, max_order_quantity="199"))


def test_explicit_residual_exit_policy():
    p = v2_profile()
    raw = fixture(
        p, [row("9", "9"), row("9", "10"), row("10", "9", volume="200"), row("11", "8", volume="100"), row("8", "7")]
    )
    cfg = replace(
        Config(),
        initial_cash="3000",
        fee_fixed="0",
        fee_bps="0",
        slippage_bps="0",
        max_allocation="1",
        max_volume_fraction="1",
        max_drawdown="0.9",
    )
    allowed = market_report(parse_market(raw, p), cfg, Strategy("trend", 2))["result"]
    blocked = market_report(
        parse_market(raw, replace(p, allow_full_exit_below_minimum=False)), cfg, Strategy("trend", 2)
    )["result"]
    assert [f["asset_quantity"] for f in allowed["fills"]] == ["300", "200", "100"]
    assert allowed["metrics"]["end_position_quantity"] == "0"
    assert blocked["metrics"]["end_position_quantity"] == "100"
    assert blocked["orders"][-1]["reason"] == "below_minimum_quantity"
