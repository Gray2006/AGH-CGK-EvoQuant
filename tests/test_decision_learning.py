import sqlite3
from copy import deepcopy
from decimal import Decimal as D

import pytest

from evoquant import decision_learning as dl
from evoquant.cli import main
from evoquant.data import parse, synthetic
from evoquant.engine import run


def test_target_duration_and_purge():
    s = dl.TenureSignal(5, 3)
    s.validate()
    prices = [D(x) for x in range(1, 13)]
    targets = [s.invested(prices[:i]) for i in range(1, len(prices) + 1)]
    assert targets == [False] * 4 + [True, True, True, False, True, True, True, False]
    with pytest.raises(ValueError):
        s.invested(prices)
    s.validate()
    assert not s.invested(prices[:1])
    result = run(synthetic(), strategy=dl.TenureSignal(5, 3))
    assert all(f["signal_date"] < f["date"] for f in result["fills"])


@pytest.fixture(scope="module")
def frozen():
    return dl.decision_study(synthetic(), source="synthetic")


def test_exact_replay_and_cash_fallback(frozen):
    assert dl.verify_study(synthetic(), frozen)
    assert all(f["train_through"] < f["evaluate_from"] for f in frozen["folds"])
    for fold in frozen["folds"]:
        eligible = [r for r in fold["training_trials"] if r["passed"]]
        if not eligible:
            assert fold["selected"] is None
            assert fold["evaluation_selected"] == {k: v["cash"] for k, v in fold["evaluation_controls"].items()}
            assert not fold["evaluation_gate_pass"]
        else:
            assert fold["selected"] in [r["spec"] for r in eligible]
    assert not frozen["automatic_deployment"]


def test_future_prices_cannot_choose_first_training_policy(frozen):
    lines = synthetic().raw.decode().splitlines()
    i = 85
    day, _, _, volume, status = lines[i].split(",")
    lines[i] = f"{day},150,170,{volume},{status}"
    altered = dl.decision_study(parse(("\n".join(lines) + "\n").encode()))
    first = frozen["folds"][0]
    other = altered["folds"][0]
    for field in ("training_scope_sha256", "training_evidence_sha256", "training_trials", "selected"):
        assert first[field] == other[field]
    assert first["evaluation_sha256"] != other["evaluation_sha256"]


def test_tampering_and_invalid_plan(frozen):
    bad = deepcopy(frozen)
    bad["folds"][0]["training_trials"][0]["passed"] ^= True
    assert not dl.verify_study(synthetic(), bad)
    with pytest.raises(ValueError):
        dl.decision_study(synthetic(), gap=0)
    with pytest.raises(ValueError):
        dl.decision_study(synthetic(), min_train=200)
    with pytest.raises(ValueError):
        dl.decision_study(synthetic(), source="market_profile")


def test_cgk_training_recovery_and_forgery(tmp_path, frozen):
    pytest.importorskip("agh_cgk")
    db = tmp_path / "journal.sqlite"
    with pytest.raises(ValueError):
        dl.learn_training(synthetic(), frozen, db, budget=0)
    first = dl.learn_training(synthetic(), frozen, db, budget=2)
    assert first["new_receipts"] == 2 and not first["complete"]
    second = dl.learn_training(synthetic(), frozen, db)
    assert second["complete"] and second["new_receipts"] == len(frozen["folds"]) * 6 - 2
    third = dl.learn_training(synthetic(), frozen, db, budget=0)
    assert third["complete"] and third["new_receipts"] == 0
    assert not third["holdout_ingested"] and not third["selection_modified"]
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from attempts").fetchone()[0] == len(frozen["folds"]) * 6
        con.execute("update attempts set problem=case when problem is null then 'experiment_failure' else null end")
    with pytest.raises(ValueError, match="differs from replay"):
        dl.learn_training(synthetic(), frozen, db, budget=0)


def test_cli_study_verify_and_budget(tmp_path, capsys):
    target = tmp_path / "report.json"
    assert main(["decision-study", "--out", str(target)]) == 0
    assert target.exists()
    assert main(["verify-decision-study", "--report", str(target)]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    assert main(["decision-study", "--out", str(target)]) != 0


def test_market_declared_rules_and_future_scope():
    from evoquant.engine import Config
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(180)["CN_A"]
    market = parse_market(raw, profile)
    config = Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    result = dl.decision_study(market.snapshot, config=config, source="market_profile", market=market)
    assert dl.verify_study(market.snapshot, result, market=market)
    assert all(f["training_controls"]["base"]["hold"]["annual_sessions"] == 252 for f in result["folds"])
    lines = raw.decode().splitlines()
    row = lines[85].split(",")
    row[10] = "0"  # auction-side buy blocked on a future day
    lines[85] = ",".join(row)
    altered = parse_market(("\n".join(lines) + "\n").encode(), profile)
    assert not dl.verify_study(altered.snapshot, result, market=altered)
    changed = dl.decision_study(altered.snapshot, config=config, source="market_profile", market=altered)
    assert changed["folds"][0]["training_scope_sha256"] == result["folds"][0]["training_scope_sha256"]
    assert changed["folds"][0]["training_evidence_sha256"] == result["folds"][0]["training_evidence_sha256"]
    assert changed["folds"][0]["evaluation_sha256"] != result["folds"][0]["evaluation_sha256"]
