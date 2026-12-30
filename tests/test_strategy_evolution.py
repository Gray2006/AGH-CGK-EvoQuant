import hashlib
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from test_online import client, wait_job

from evoquant import online
from evoquant.data import parse, synthetic
from evoquant.engine import Config
from evoquant.strategy_evolution import evolve, verify
from evoquant.studio2 import Studio2


@pytest.fixture(scope="module")
def frozen():
    return evolve(synthetic(), source="synthetic")


def test_frozen_generations_and_exact_replay(frozen):
    assert verify(synthetic(), frozen)
    assert frozen["research_only"] and not frozen["automatic_deployment"]
    assert frozen["model_calls"] == frozen["model_tokens"] == 0
    assert len(frozen["folds"]) == 3
    for i, f in enumerate(frozen["folds"]):
        assert f["train_through"] < f["evaluate_from"]
        assert 16 <= f["training"]["candidate_count"] <= 32
        if i and frozen["folds"][i - 1]["training"]["selected_candidate"] is not None:
            assert f["training"]["candidate_count"] > 16
        assert f["challenger"] == f["training"]["selected_spec"]
        assert not f["training"]["holdout_accessed"]
        if i:
            assert frozen["folds"][i - 1]["evaluate_through"] < f["evaluate_from"]
            assert frozen["folds"][i - 1]["incumbent_after"] == f["incumbent_before"]
    invalid = deepcopy(frozen)
    invalid["folds"][0]["decision"] = "adopt_research_challenger"
    assert not verify(synthetic(), invalid)
    with pytest.raises(ValueError):
        evolve(synthetic(), cycles=5)


def test_future_change_does_not_change_frozen_challenger(frozen):
    lines = synthetic().raw.decode().splitlines()
    day, _, _, volume, status = lines[85].split(",")
    lines[85] = f"{day},150,170,{volume},{status}"
    mutated = evolve(parse(("\n".join(lines) + "\n").encode()))
    first, changed = frozen["folds"][0], mutated["folds"][0]
    for key in ("training", "challenger", "commitment_sha256"):
        assert first[key] == changed[key]
    assert first["evaluation_sha256"] != changed["evaluation_sha256"]


def test_actual_adoption_and_cash_rollback():
    rows = ["date,open,close,volume,tradable"]
    price = D(100)
    for i in range(161):
        close = price + (D("0.5") if i < 121 else D("-0.7"))
        rows.append(f"{date(2020, 1, 1) + timedelta(days=i)},{price},{close},100000,1")
        price = close
    result = evolve(
        parse(("\n".join(rows) + "\n").encode()), Config(fee_fixed="0", fee_bps="0", slippage_bps="0"), cycles=2
    )
    assert result["folds"][0]["decision"] == "adopt_research_challenger"
    assert result["folds"][1]["decision"] == "rollback_to_cash"
    assert result["final_research_incumbent"] is None


def test_market_rules_replay_and_scope():
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(180)["CN_A"]
    market = parse_market(raw, profile)
    r = evolve(
        market.snapshot,
        Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0"),
        source="market_profile",
        market=market,
        cycles=2,
    )
    assert verify(market.snapshot, r, market=market)
    assert all(f["training"]["market_profile"]["market"] == "CN_A" for f in r["folds"])


def test_actual_desktop_and_replay(tmp_path):
    b = Studio2(tmp_path)
    result = b.run_action("strategy-evolution", {"cycles": "2"})
    assert result["ok"], result
    data = result["result"]["data"]
    assert data["verified"] and len(result["result"]["rows"]) == 2
    before = (tmp_path / data["path"] / "report.json").read_bytes()
    assert b.run_action("replay", {"run": data["path"]})["ok"]
    assert (tmp_path / data["path"] / "report.json").read_bytes() == before


def test_online_evolution_same_result_as_desktop(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    b = Studio2(tmp_path / "desktop")
    d = b.run_action("strategy-evolution", {"cycles": "2"})
    assert d["ok"], d
    data = d["result"]["data"]
    expected = (tmp_path / "desktop" / data["path"] / "report.json").read_bytes()
    root = tmp_path / "online"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    with client(online.create_app(root)) as c:
        assert "strategy-evolution" in c.get("/api/v1/catalog", headers=auth).json()["actions"]
        job = c.post(
            "/api/v1/jobs",
            json={"request_id": "a" * 32, "action": "strategy-evolution", "values": {"cycles": "2"}},
            headers=auth,
        ).json()["id"]
        result = wait_job(c, job, auth)
        assert result["status"] == "succeeded", result
        receipt = result["result"]["receipt"]
        assert receipt["verified_replay"] and receipt["artifact_sha256"] == hashlib.sha256(expected).hexdigest()
        assert c.get(f"/api/v1/jobs/{job}/artifact", headers=auth).content == expected
