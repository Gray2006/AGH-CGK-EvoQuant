import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal

import pytest

from evoquant.data import FIELDS
from evoquant.engine import Config
from evoquant.portfolio import (
    SCHEMA,
    default_study,
    load_portfolio,
    portfolio_report,
    portfolio_study,
    verify_portfolio,
    write_demo,
)
from evoquant.report import digest, encoded
from evoquant.strategy_dsl import SCHEMA as DSL_SCHEMA

D = Decimal


def test_portfolio_same_currency_shared_cash_and_replay(tmp_path):
    p = write_demo(tmp_path / "demo")
    r = portfolio_report(p)
    assert verify_portfolio(p, r)
    for result in r["results"].values():
        assert result["ledger_reconciled_sessions"] == 240
        assert all(x["cash_minor"] >= 0 and min(x["positions"].values()) >= 0 for x in result["curve"])
        assert all(f["signal_date"] < f["date"] and f["quantity"] > 0 for f in result["fills"])
        assert all(
            sum(D(w) for w in x["target_weights"].values()) <= D("0.90000000000000000000000000000000000001")
            for x in result["curve"]
        )
    assert r["results"]["base"]["metrics"]["fills"] > 0
    assert r["automatic_deployment"] is False
    r["results"]["base"]["curve"][0]["cash_minor"] = 0
    assert not verify_portfolio(p, r)


@pytest.mark.parametrize(
    "mode", ["fixed", "equal_active", "inverse_volatility", "greedy_min_variance", "multifactor_rotation"]
)
def test_allocation_modes_bound_weights(tmp_path, mode):
    p = write_demo(tmp_path / "demo")
    m = json.loads(p.read_bytes())
    m["allocation_mode"] = mode
    p.write_bytes(encoded(m))
    r = portfolio_report(p)
    assert r["results"]["base"]["metrics"]["fills"] > 0
    for row in r["results"]["base"]["curve"]:
        assert all(D(x) <= D(".4") for x in row["target_weights"].values())
        assert sum(D(x) for x in row["target_weights"].values()) <= D(".90000000000000000000000000000000000001")


def change_data(p, *, start, factor="1.1", shift=False, subindex=0):
    m = json.loads(p.read_bytes())
    entry = m["assets"][subindex]
    csv = p.parent / entry["csv"]
    lines = csv.read_text().splitlines()
    header = lines[0]
    rows = []
    for i, line in enumerate(lines[1:]):
        parts = line.split(",")
        if i >= start:
            if shift:
                parts[0] = (date.fromisoformat(parts[0]) + timedelta(days=1)).isoformat()
            else:
                parts[2] = str((D(parts[2]) * D(factor)).quantize(D("0.01")))
        rows.append(",".join(parts))
    raw = ("\n".join([header, *rows]) + "\n").encode()
    csv.write_bytes(raw)
    entry["sha256"] = digest(raw)
    p.write_bytes(encoded(m))


def test_no_current_close_or_future_leakage(tmp_path):
    p = write_demo(tmp_path / "demo")
    one = portfolio_report(p)["results"]["base"]
    change_data(p, start=79)
    two = portfolio_report(p)["results"]["base"]
    day = one["curve"][79]["date"]
    assert one["curve"][:79] == two["curve"][:79]
    assert [f for f in one["fills"] if f["date"] <= day] == [f for f in two["fills"] if f["date"] <= day]
    assert one["curve"][79]["equity_minor"] != two["curve"][79]["equity_minor"]


def test_reject_unaligned_and_digest_tamper(tmp_path):
    p = write_demo(tmp_path / "demo")
    change_data(p, start=10, shift=True)
    with pytest.raises(ValueError, match="align"):
        load_portfolio(p)
    p = write_demo(tmp_path / "other")
    m = json.loads(p.read_bytes())
    (p.parent / m["assets"][0]["csv"]).write_text("tampered")
    with pytest.raises(ValueError, match="digest"):
        load_portfolio(p)


def crash_fixture(root):
    root.mkdir()
    entries = []
    for j in range(2):
        rows = [",".join(FIELDS)]
        for i in range(12):
            day = date(2020, 1, 1) + timedelta(days=i)
            x = 100 if j == 0 else 90
            if j == 0 and i >= 4:
                x = 20
            tradable = not (j == 0 and i in {3, 5})
            rows.append(f"{day},{x},{x},{10000 if tradable else 0},{int(tradable)}")
        p = root / f"{j}.csv"
        raw = ("\n".join(rows) + "\n").encode()
        p.write_bytes(raw)
        entries.append(
            {
                "symbol": f"X{j}",
                "csv": p.name,
                "sha256": digest(raw),
                "weight": "0.4",
                "strategies": [
                    {"weight": "1", "spec": {"schema": DSL_SCHEMA, "expression": "close > 0", "parameters": {}}}
                ],
            }
        )
    m = {
        "schema": SCHEMA,
        "currency": "USD",
        "config": asdict(
            Config(fee_fixed="0", fee_bps="0", slippage_bps="0", max_drawdown="0.05", max_volume_fraction="0.1")
        ),
        "max_asset_weight": "0.45",
        "rebalance_every": 1,
        "risk_lookback": 5,
        "allocation_mode": "fixed",
        "assets": entries,
    }
    p = root / "manifest.json"
    p.write_bytes(encoded(m))
    return p


def test_drawdown_stopped_halted_exit_and_recovery(tmp_path):
    p = crash_fixture(tmp_path / "crash")
    r = portfolio_report(p)["results"]["base"]
    assert r["metrics"]["risk_stopped"]
    crash = r["curve"][4]
    assert crash["risk_stopped"] and crash["positions"]["X0"] > 0
    assert any(o["symbol"] == "X0" and o["reason"] == "halted" for o in r["orders"])
    assert all(f["side"] == "sell" for f in r["fills"] if f["date"] >= crash["date"])
    assert not any(r["curve"][-1]["positions"].values())


def test_portfolio_training_selection_not_lookahead(tmp_path):
    p = write_demo(tmp_path / "demo")
    spec = default_study()
    first = portfolio_study(p, spec)
    assert len(first["folds"]) == 2 and first["train_trials"] == 16
    change_data(p, start=first["folds"][0]["test_start"])
    second = portfolio_study(p, spec)
    assert first["folds"][0]["training_trials"] == second["folds"][0]["training_trials"]
    assert first["folds"][0]["selected"] == second["folds"][0]["selected"]
    assert first["folds"][0]["holdout"] != second["folds"][0]["holdout"]


def test_desktop_portfolio_and_mining_replay(tmp_path):
    from evoquant.desktop_service import mining_experiment, portfolio_experiment, reopen_mining, reopen_portfolio

    p = write_demo(tmp_path / "input")
    result = portfolio_experiment(tmp_path / "workspace", p)
    assert result["verified"] and reopen_portfolio(result["path"]) == result
    study = portfolio_experiment(tmp_path / "workspace", p, study=True)
    assert study["verified"] and reopen_portfolio(study["path"]) == study
    (p.parent / "asset-0.csv").write_text("changed")
    assert reopen_portfolio(result["path"]) == result
    mined = mining_experiment(tmp_path / "workspace", None, None, None, Config())
    assert mined["verified"] and mined["report"]["candidate_count"] == 48
    assert reopen_mining(mined["path"]) == mined


def test_rotation_tied_ranks_downside_and_cash():
    from evoquant.portfolio import ROTATION, allocate, rotation_scores

    histories = {
        "smooth": [10, 11, 12, 13, 14, 15],
        "scaled": [20, 22, 24, 26, 28, 30],
        "volatile": [10, 18, 12, 13, 14, 15],
        "flat": [10] * 6,
        "blocked": [10, 20, 30, 40, 50, 60],
    }
    histories = {k: list(map(D, v)) for k, v in histories.items()}
    votes = dict.fromkeys(histories, D(1))
    votes["blocked"] = D(0)
    scores = rotation_scores(votes, histories, 5)
    assert scores["smooth"] == scores["scaled"] > scores["volatile"] > 0
    assert scores["flat"] == scores["blocked"] == 0
    assert scores == rotation_scores(dict(reversed(votes.items())), histories, 5)
    weights, reason = allocate([], votes, histories, ROTATION, D(".8"), D(".5"), 6)
    assert not any(weights.values()) and reason == "risk_warmup"
    weights, reason = allocate([], votes, dict.fromkeys(votes, histories["flat"]), ROTATION, D(".8"), D(".5"), 5)
    assert not any(weights.values()) and reason == "rotation_cash"


def test_rotation_prior_close_and_evidence_replay(tmp_path):
    p = write_demo(tmp_path / "demo")
    m = json.loads(p.read_bytes())
    m["allocation_mode"] = "multifactor_rotation"
    p.write_bytes(encoded(m))
    report = portfolio_report(p)
    curve = report["results"]["base"]["curve"]
    assert verify_portfolio(p, report)
    day = next(i for i, row in enumerate(curve) if row.get("rotation_scores") and i > 50)
    change_data(p, start=day)
    after = portfolio_report(p)["results"]["base"]["curve"]
    assert curve[:day] == after[:day]
    assert curve[day]["rotation_scores"] == after[day]["rotation_scores"]
    assert curve[day]["target_weights"] == after[day]["target_weights"]


def test_rotation_paired_holdouts_and_training_isolation(tmp_path):
    from evoquant.portfolio import ROTATION
    from evoquant.studio2_tools import visible_result

    p = write_demo(tmp_path / "demo")
    spec = dict(default_study(), modes=[ROTATION, "equal_active"])
    study = portfolio_study(p, spec)
    assert any("多因子轮动" in row["策略/情景"] for row in visible_result(study)["rows"])
    for fold in study["folds"]:
        for mode in spec["modes"]:
            for cost in ("base", "double_cost"):
                metrics = fold["holdout"][f"paired_{mode}_5_{cost}"]
                assert "net_return" in metrics and "fills" in metrics
    first = study["folds"][0]
    change_data(p, start=first["test_start"])
    changed = portfolio_study(p, spec)["folds"][0]
    assert first["training_trials"] == changed["training_trials"]
    assert first["selected"] == changed["selected"]
    assert first["holdout"] != changed["holdout"]
