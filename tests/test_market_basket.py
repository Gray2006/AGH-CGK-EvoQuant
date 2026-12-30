import json
from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest

from evoquant.market import mechanism_fixtures, parse_market
from evoquant.market_basket import load_basket, simulate


@pytest.mark.parametrize("market", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_market_cash_and_prefix(market):
    profile, raw = mechanism_fixtures(160)[market]
    x = parse_market(raw, profile)
    result = simulate([x], "1000000", 5, "adaptive")
    assert result["fills"]
    assert all(D(r["available"]) >= 0 and r["count"] <= 1 for r in result["curve"])
    assert all(D(f["quantity"]) % x.execution.quantity_step == 0 for f in result["fills"])
    assert len({f["date"] for f in result["fills"]}) == len(result["fills"])
    prefix = replace(x, snapshot=replace(x.snapshot, bars=x.snapshot.bars[:80]))
    assert simulate([prefix], "1000000", 5, "adaptive")["curve"] == result["curve"][:80]


def test_cn_shared_cash(tmp_path):
    profile, raw = mechanism_fixtures(160)["CN_A"]
    manifest = []
    for symbol in ("600001", "600002", "600003"):
        row = {"profile": symbol + ".json", "csv": symbol + ".csv"}
        manifest.append(row)
        (tmp_path / row["profile"]).write_text(json.dumps(asdict(replace(profile, instrument=symbol))))
        (tmp_path / row["csv"]).write_bytes(raw.replace(profile.instrument.encode(), symbol.encode()))
    path = tmp_path / "basket.json"
    path.write_text(json.dumps(manifest))
    from evoquant.studio2 import Studio2

    studio = Studio2(tmp_path / "work")
    token = studio._tools._register_selection("market-basket", "basket", path)["token"]
    result = studio.run_action("market-basket", {"basket": token})
    assert result["ok"], result
    assert result["result"]["data"]["market"] == "CN_A"
    data = load_basket(path)
    r = simulate(data, "1000000", 2, "balanced")
    assert max(x["count"] for x in r["curve"]) == 2
    assert any(D(x["available"]) < D(x["cash"]) for x in r["curve"])
    assert not simulate(data, "100", 2, "adaptive")["fills"]
    assert not simulate(data, "1000000", 2, "growth", reserve_pct="100")["fills"]


def test_cn_demo_restricted_sides(tmp_path):
    from evoquant.market_basket import demo_cn
    from evoquant.studio2 import Studio2

    response = Studio2(tmp_path).run_action("market-basket", {})
    assert response["ok"], response
    assert response["result"]["data"]["synthetic"]
    x = demo_cn()[0]
    blocked = tuple(replace(s, buy_allowed=False) for s in x.execution.sessions)
    y = replace(x, execution=replace(x.execution, sessions=blocked))
    assert not simulate([y], "1000000", 3, "balanced")["fills"]
