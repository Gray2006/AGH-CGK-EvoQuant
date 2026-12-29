from __future__ import annotations

import json
from dataclasses import asdict
from decimal import Decimal as D
from decimal import localcontext

import pytest

from evoquant import portfolio
from evoquant.cli import main
from evoquant.data import FIELDS, load
from evoquant.engine import Config
from evoquant.portfolio_compose import compose, write_compose_demo
from evoquant.portfolio_integrity import CONTRACT, LEGACY_CONTRACT, proportional_price_path
from evoquant.report import digest, encoded
from evoquant.strategy_dsl import SCHEMA as DSL_SCHEMA


def _copy_path(source, target, *, scale, target_dates=None):
    rows = source.read_text(encoding="utf-8").splitlines()[1:]
    out = [",".join(FIELDS)]
    for i, line in enumerate(rows):
        day, opening, closing, volume, tradable = line.split(",")
        if target_dates is not None:
            day = target_dates[i]
        out.append(f"{day},{D(opening) * scale:.2f},{D(closing) * scale:.2f},{int(volume) * 2},{tradable}")
    raw = ("\r\n".join(out) + "\r\n").encode()
    target.write_bytes(raw)
    return digest(raw)


def test_same_economic_path_different_bytes_is_not_diversification(tmp_path, monkeypatch):
    manifest = portfolio.write_demo(tmp_path / "fixture")
    m = json.loads(manifest.read_bytes())
    a, b = m["assets"][:2]
    first = manifest.parent / a["csv"]
    second = manifest.parent / b["csv"]
    b["sha256"] = _copy_path(first, second, scale=D(2))
    manifest.write_bytes(encoded(m))
    assert a["sha256"] != b["sha256"]
    s1, s2 = load(first), load(second)
    with localcontext() as ctx:
        ctx.prec = 7
        assert proportional_price_path(s1) == proportional_price_path(s2)
    # Old report can still be exactly reverified, but no new strict outcome calculation.
    old = portfolio.portfolio_report(manifest, contract=LEGACY_CONTRACT)
    assert "research_contract" not in old
    path = manifest.parent / "prior-legacy.json"
    path.write_bytes(encoded(old))
    assert main(["verify-portfolio", "--manifest", str(manifest), "--report", str(path)]) == 0

    def forbidden(*args, **kwargs):
        raise AssertionError("invalid input must be rejected before strategy simulation")

    monkeypatch.setattr(portfolio, "_simulate", forbidden)
    assert main(["portfolio-run", "--manifest", str(manifest), "--out", str(manifest.parent / "new.json")]) == 2
    assert main(["portfolio-study", "--manifest", str(manifest), "--out", str(manifest.parent / "study.json")]) == 2
    assert not (manifest.parent / "new.json").exists()


def test_re_dated_training_as_holdout_rejected_before_commitment(tmp_path, monkeypatch):
    import evoquant.portfolio_compose as module

    plan_path = write_compose_demo(tmp_path / "fixture")
    plan = json.loads(plan_path.read_bytes())
    a = plan["assets"][0]
    training = plan_path.parent / a["training_csv"]
    evaluation = plan_path.parent / a["evaluation_csv"]
    ev_dates = [line.split(",")[0] for line in evaluation.read_text().splitlines()[1:]]
    a["evaluation_sha256"] = _copy_path(training, evaluation, scale=D(2), target_dates=ev_dates)
    plan_path.write_bytes(encoded(plan))
    assert a["training_sha256"] != a["evaluation_sha256"]
    assert load(evaluation).bars[0].day > load(training).bars[-1].day
    assert proportional_price_path(load(training)) == proportional_price_path(load(evaluation))

    def forbidden(*args, **kwargs):
        raise AssertionError("economic duplicate must be stopped before evaluating strategy or verifying mining")

    monkeypatch.setattr(module, "verify_mining", forbidden)
    monkeypatch.setattr(module, "portfolio_report", forbidden)
    bundle = tmp_path / "commit"
    with pytest.raises(ValueError, match="duplicate proportional economic price path"):
        compose(plan_path, bundle)
    assert not (bundle / "commitment.sqlite").exists()


def _fee_case(root):
    root.mkdir()
    assets = []
    for j in range(2):
        rows = [",".join(FIELDS)]
        for i in range(1, 13):
            price = "1" if j == 0 or i <= 2 else "1.01"
            rows.append(f"2024-01-{i:02d},{price},{price},100000,1")
        raw = ("\n".join(rows) + "\n").encode()
        file = f"{j}.csv"
        (root / file).write_bytes(raw)
        assets.append(
            {
                "symbol": f"X{j}",
                "csv": file,
                "sha256": digest(raw),
                "weight": "0.45",
                "strategies": [
                    {"weight": "1", "spec": {"schema": DSL_SCHEMA, "expression": "close > 0", "parameters": {}}}
                ],
            }
        )
    m = {
        "schema": portfolio.SCHEMA,
        "currency": "USD",
        "config": asdict(
            Config(fee_fixed="0", fee_bps="1000", slippage_bps="0", max_drawdown="1", max_volume_fraction="1")
        ),
        "max_asset_weight": "0.45",
        "rebalance_every": 1,
        "risk_lookback": 5,
        "allocation_mode": "fixed",
        "assets": assets,
    }
    manifest = root / "manifest.json"
    manifest.write_bytes(encoded(m))
    return manifest


def test_fees_cannot_push_already_held_asset_above_cap_on_later_buy(tmp_path):
    p = _fee_case(tmp_path / "case")
    old = portfolio.portfolio_report(p, contract=LEGACY_CONTRACT)
    assert D(old["results"]["base"]["curve"][1]["weights"]["X0"]) > D(".45")
    assert old["results"]["base"]["curve"][1]["mark_cap_breach"]
    assert old["results"]["base"]["fills"][0]["quantity"] == 4306
    assert old["results"]["base"]["fills"][1]["quantity"] == 3950
    modern = portfolio.portfolio_report(p)
    assert modern["research_contract"] == CONTRACT
    assert modern["schema"] == portfolio.REPORT_SCHEMA
    assert modern["execution_integrity"]["all_asset_caps_after_each_buy"]
    for result in modern["results"].values():
        assert result["metrics"]["post_buy_cap_breach_fills"] == 0
        assert not result["curve"][1]["mark_cap_breach"]
        buys = [f for f in result["fills"] if f["side"] == "buy"]
        assert buys
        for f in buys:
            equity = D(f["open_equity_after_minor"])
            assert f["open_caps_satisfied_after_fill"]
            assert D(f["open_gross_after_minor"]) <= equity * D(".9")
            assert all(D(x) <= equity * D(".45") for x in f["open_marked_asset_values_after_minor"].values())
    assert portfolio.verify_portfolio(p, old) and portfolio.verify_portfolio(p, modern)


def test_default_gui_and_cli_compatibility_and_unverified_declaration(tmp_path):
    from evoquant.desktop_service import portfolio_experiment, reopen_portfolio

    p = portfolio.write_demo(tmp_path / "fixture")
    report = portfolio.portfolio_report(p)
    i = report["data_integrity"]
    assert i["economic_path_uniqueness_checked"]
    assert len(set(i["price_path_sha256"].values())) == 3
    assert not any(
        i[k]
        for k in (
            "source_identity_verified",
            "source_vintage_verified",
            "calendar_verified",
            "currency_verified",
            "opening_tradability_verified",
            "independence_verified",
        )
    )
    for study in (False, True):
        # Original UI service dispatch sees the same outer envelope and new explicit contract.
        result = portfolio_experiment(tmp_path / "workspace", p, study=study)
        assert result["verified"] and result["report"]["research_contract"] == CONTRACT
        assert reopen_portfolio(result["path"]) == result
        r = result["report"]
        assert r["schema"] == (portfolio.STUDY_SCHEMA if study else portfolio.REPORT_SCHEMA)
        if study:
            assert r["execution_integrity"]["all_asset_caps_after_each_buy"]
            for fold in r["folds"]:
                assert all(t["base"]["post_buy_cap_breach_fills"] == 0 for t in fold["training_trials"])


def test_unknown_contract_does_not_fall_back(tmp_path):
    p = portfolio.write_demo(tmp_path / "fixture")
    report = portfolio.portfolio_report(p)
    report["research_contract"] = "evoquant.portfolio-research/999"
    r = p.parent / "bad.json"
    r.write_bytes(encoded(report))
    assert main(["verify-portfolio", "--manifest", str(p), "--report", str(r)]) == 2
