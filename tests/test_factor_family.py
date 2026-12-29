import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.data import Snapshot, synthetic
from evoquant.engine import Config
from evoquant.factor_family import FAMILY_SCHEMA, catalog_candidates, default_catalog, select_family
from evoquant.report import digest
from evoquant.strategy_research import expression_study, verify_expression


def test_catalog_normalizes_order_and_deduplicates():
    original = default_catalog()
    a, ga = catalog_candidates(original)
    b, gb = catalog_candidates({**original, "families": list(reversed(original["families"]))})
    assert a == b and ga == gb and sum(len(g.variants) for g in ga) == 9
    duplicate = deepcopy(original)
    duplicate["families"][1]["grid"] = duplicate["families"][0]["grid"]
    with pytest.raises(ValueError, match="duplicate bound"):
        catalog_candidates(duplicate)


@pytest.mark.parametrize("kind", ["name", "schema", "code", "small", "budget", "duplicate_name"])
def test_invalid_catalog_rejected(kind):
    c = default_catalog()
    if kind == "name":
        c["families"][0]["name"] = "bad!name"
    elif kind == "schema":
        c["families"][0]["additional"] = {}
    elif kind == "code":
        c["families"][0]["grid"]["expression"] = "__import__('os')"
    elif kind == "small":
        c["families"][0]["grid"]["parameters"]["p_period"] = [5, 10]
    elif kind == "budget":
        for f in c["families"]:
            f["grid"]["parameters"]["p_period"] = list(range(5, 11))
    else:
        c["families"][0]["name"] = c["families"][1]["name"]
    with pytest.raises(ValueError):
        catalog_candidates(c)


def test_select_only_global_training_winner_and_reject_spike():
    _, groups = catalog_candidates(default_catalog())
    trials = []
    for group_index, group in enumerate(groups):
        # Higher isolated spike in group 2 loses against stable group 1.
        scores = [["0.02", "0.03", "0.01"], ["0.04", "0.05", "0.03"], ["0.01", "0.50", "0.01"]][group_index]
        trials.extend(
            {
                "candidate": v.compiled().identity,
                "base": {"net_return": score, "max_drawdown": "0.02"},
                "double_cost": {"net_return": score},
                "eligible": True,
            }
            for v, score in zip(group.variants, scores, strict=True)
        )
    index, records = select_family(groups, trials)
    assert index == 4 and records[2]["training_winner"] is None
    tampered = deepcopy(trials)
    tampered[0]["candidate"] = "bad"
    with pytest.raises(ValueError):
        select_family(groups, tampered)


def test_family_study_replay_single_policy_per_fold():
    snap = synthetic()
    report = expression_study(snap, default_catalog(), source="synthetic", robust=True, family=True)
    assert report["schema"] == FAMILY_SCHEMA
    assert report["family_protocol"]["total_declared_candidates"] == 9
    assert report["training_trials"] == 36 and report["test_backtests"] == 16
    assert all(len(f["family_training"]) == 3 and len(f["training_scope_sha256"]) == 64 for f in report["folds"])
    assert report["family_protocol"]["multiplicity_status"] == "not_inferred_from_dependent_chronological_folds"
    assert verify_expression(snap, report)
    report["folds"][0]["training_evidence_sha256"] = "0" * 64
    assert not verify_expression(snap, report)


def test_future_perturbation_preserves_training_receipt_and_selection():
    snap = synthetic()
    original = expression_study(snap, default_catalog(), robust=True, family=True)
    bars = list(snap.bars)
    start = original["folds"][0]["test_start"]
    bars[start:] = [replace(b, close=b.close * Decimal("1.02")) for b in bars[start:]]
    altered = Snapshot(tuple(bars), digest(b"future changed"), b"")
    changed = expression_study(altered, default_catalog(), robust=True, family=True)
    a, b = original["folds"][0], changed["folds"][0]
    for key in (
        "training_evidence_sha256",
        "training_scope_sha256",
        "family_training",
        "selected_candidate",
        "selected_family",
    ):
        assert a[key] == b[key]
    assert a["holdout_sha256"] != b["holdout_sha256"]
    assert a["paired_daily_excess_vs_trend20"] != b["paired_daily_excess_vs_trend20"]


def test_family_cli_and_desktop_frozen_replay(tmp_path):
    from evoquant.desktop_service import reopen_strategy, strategy_experiment

    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(default_catalog()))
    out = tmp_path / "report.json"
    assert main(["strategy-family", "--catalog", str(path), "--out", str(out)]) == 0
    assert main(["verify-strategy", str(out)]) == 0
    report = strategy_experiment(
        tmp_path, None, None, "", "{}", Config(), study=True, robust=True, family_catalog_json=path.read_text()
    )
    assert report["report"]["schema"] == FAMILY_SCHEMA and reopen_strategy(report["path"]) == report
    (report["path"] / "spec.json").write_text("{}")
    with pytest.raises(ValueError, match="配置"):
        reopen_strategy(report["path"])


@pytest.mark.parametrize("market_name", ["CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"])
def test_family_market_contract(market_name):
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(240)[market_name]
    market = parse_market(raw, profile)
    cfg = Config(initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    result = expression_study(
        market.snapshot, default_catalog(), cfg, source="market_profile", market=market, robust=True, family=True
    )
    assert verify_expression(market.snapshot, result, market)


def test_positive_family_selection_on_known_monotone_fixture():
    snap = synthetic()
    bars = tuple(
        replace(b, open=Decimal(100) + Decimal(i) / 100, close=Decimal(100) + Decimal(i + 1) / 100)
        for i, b in enumerate(snap.bars)
    )
    market = Snapshot(bars, digest(b"monotone test fixture"), b"")
    cfg = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    result = expression_study(market, default_catalog(), cfg, min_train=80, test_size=30, robust=True, family=True)
    assert len(result["folds"]) == 5
    assert all(f["selected_family"] in {"momentum_confirmation", "volatility_filter"} for f in result["folds"])
    assert verify_expression(market, result)


def test_cgk_training_budget_restart_tamper_and_future_dedup(tmp_path):
    pytest.importorskip("agh_cgk")
    import sqlite3
    from contextlib import closing

    from evoquant.factor_learning import learn_family_training

    snap = synthetic()
    report = expression_study(snap, default_catalog(), robust=True, family=True)
    db = tmp_path / "cgk.sqlite"
    corrupt = deepcopy(report)
    corrupt["folds"][0]["training_trials"][0]["eligible"] = not corrupt["folds"][0]["training_trials"][0]["eligible"]
    with pytest.raises(ValueError, match="reproduce"):
        learn_family_training(snap, corrupt, db)
    assert not db.exists()
    first = learn_family_training(snap, report, db, budget=3)
    assert first["new_training_receipts"] == 3 and not first["complete"]
    second = learn_family_training(snap, report, db, budget=32)
    assert second["new_training_receipts"] == 15 and second["complete"]
    assert learn_family_training(snap, report, db, budget=0)["new_training_receipts"] == 0
    assert learn_family_training(snap, report, db)["new_training_receipts"] == 0
    # Change only the last holdout; neither fold's training contents change.
    bars = list(snap.bars)
    start = report["folds"][-1]["test_start"]
    bars[start:] = [replace(b, close=b.close * Decimal("1.02")) for b in bars[start:]]
    altered = Snapshot(tuple(bars), digest(b"last holdout changed"), b"")
    changed = expression_study(altered, default_catalog(), robust=True, family=True)
    assert changed["input_sha256"] != report["input_sha256"]
    assert learn_family_training(altered, changed, db)["new_training_receipts"] == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT project,goal,sample,strategy,problem FROM attempts").fetchall()
        assert len(rows) == 18
        assert all(r[1] == "factor-training-screen" and r[0].startswith("evoquant:factor:") for r in rows)
        assert not any(report["folds"][-1]["holdout_sha256"] in repr(r) for r in rows)
        conn.execute("UPDATE attempts SET problem='unexpected-tamper' WHERE rowid=(SELECT min(rowid) FROM attempts)")
        conn.commit()
    with pytest.raises(ValueError, match="differ"):
        learn_family_training(snap, report, db)


def test_cgk_desktop_import_and_reopen(tmp_path):
    pytest.importorskip("agh_cgk")
    from evoquant.desktop_service import learn_family, strategy_experiment

    result = strategy_experiment(
        tmp_path,
        None,
        None,
        "",
        "{}",
        Config(),
        study=True,
        robust=True,
        family_catalog_json=json.dumps(default_catalog()),
    )
    first = learn_family(tmp_path, result["path"])
    second = learn_family(tmp_path, result["path"])
    assert first["verified"] and first["report"]["new_training_receipts"] == 18
    assert second["report"]["new_training_receipts"] == 0


def test_training_identity_binds_market_session_limits():
    from evoquant.factor_family import training_scope
    from evoquant.market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(240)["US_EQUITY"]
    market = parse_market(raw, profile)
    snap = replace(market.snapshot, bars=market.snapshot.bars[:80])
    sessions = list(market.execution.sessions)
    sessions[0] = replace(sessions[0], buy_allowed=not sessions[0].buy_allowed)
    changed = replace(market, execution=replace(market.execution, sessions=tuple(sessions)))
    cfg = Config()
    assert training_scope(snap, cfg, market, default_catalog(), "market_profile") != training_scope(
        snap, cfg, changed, default_catalog(), "market_profile"
    )
    sessions = list(market.execution.sessions)
    sessions[-1] = replace(sessions[-1], buy_allowed=not sessions[-1].buy_allowed)
    changed = replace(market, execution=replace(market.execution, sessions=tuple(sessions)))
    assert training_scope(snap, cfg, market, default_catalog(), "market_profile") == training_scope(
        snap, cfg, changed, default_catalog(), "market_profile"
    )


def test_training_quality_market_calendar_and_flat_quotes():
    from evoquant.daily_quality import daily_quality

    bars = synthetic().bars[:6]
    assert not daily_quality(bars, "CN_A")["issues"]
    assert "missing_daily_bar" in daily_quality(bars, "CRYPTO_SPOT")["issues"]
    repeated = [replace(bars[0], day=b.day) for b in bars]
    assert not daily_quality(repeated[:4], None)["issues"]
    assert daily_quality(repeated, None)["issues"] == {"repeated_quotes": str(bars[4].day)}
    halted = [replace(b, tradable=False, volume=0, close=b.open) for b in repeated]
    assert set(daily_quality(halted, None)["issues"]) == {"no_tradable_sessions"}
    first = replace(bars[0], close=bars[0].open * 2)
    assert "intraday_discontinuity" in daily_quality([first], None)["issues"]


def test_training_quality_isolates_bad_fold_and_preserves_budget(tmp_path):
    pytest.importorskip("agh_cgk")
    from evoquant.data import parse
    from evoquant.factor_learning import learn_family_training
    from evoquant.studio2_tools import visible_result

    def study(index, db):
        rows = synthetic().raw.decode().splitlines()
        for i in range(index, index + 5):
            rows[i + 1] = rows[i + 1].split(",")[0] + ",100,100,100000,1"
        snap = parse(("\n".join(rows) + "\n").encode())
        report = expression_study(snap, default_catalog(), robust=True, family=True)
        return learn_family_training(snap, report, db, budget=20)

    db = tmp_path / "study.sqlite"
    result = study(120, db)
    assert result["quality_blocked_folds"] == 1
    assert result["new_training_receipts"] == 9 and result["remaining_budget"] == 11
    good, blocked = result["records"]
    assert good["complete"] and sum(good["training_failures"].values()) <= 9
    assert blocked["training_failures"] is None and not result["complete"]
    rows = visible_result({"verified": True, "report": result})["rows"]
    assert rows[1]["学习"] == "已跳过" and "连续重复行情" in rows[1]["行情检查"]
    assert study(120, db)["new_training_receipts"] == 0
    future = study(210, db)
    assert future["complete"] and future["new_training_receipts"] == 9
    empty = tmp_path / "blocked.sqlite"
    assert study(10, empty)["remaining_budget"] == 20
    assert not empty.exists()
