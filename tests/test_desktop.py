"""Desktop service uses the same auditable core, plus optional actual Tk callbacks."""

import json
from pathlib import Path

import pytest

from evoquant import desktop_service as svc
from evoquant.data import synthetic
from evoquant.engine import Config


def test_desktop_demo_reopen_rejects_tampered_result(tmp_path):
    preview = svc.preview(None)
    assert preview["count"] == 240 and len(preview["rows"]) == 200
    output = svc.backtest(tmp_path, None, None, Config(), 20)
    assert output["verified"] and len(output["results"]) == 4
    path = output["path"]
    assert svc.reopen(path)["results"] == output["results"]
    other = svc.backtest(tmp_path, None, None, Config(), 20)
    assert other["path"] != path
    (path / "results.json").write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        svc.reopen(path)


def test_desktop_user_csv_immutable_and_invalid_input(tmp_path):
    csv = tmp_path / "source.csv"
    raw = synthetic().raw
    csv.write_bytes(raw)
    output = svc.backtest(tmp_path / "runs", csv, None, Config(), 20)
    assert output["source"] == "用户提供"
    assert csv.read_bytes() == raw
    csv.write_text("invalid")
    with pytest.raises(ValueError, match="CSV"):
        svc.preview(csv)
    assert svc.reopen(output["path"])["verified"]
    with pytest.raises(ValueError):
        svc.backtest(tmp_path, None, Path("not_found.json"), Config(), 20)
    with pytest.raises(ValueError):
        svc.backtest(tmp_path, None, None, Config(max_allocation="2"), 20)


def test_desktop_market_and_rolling_frozen_inputs(tmp_path):
    svc.invoke("market-demo", "--out", tmp_path / "markets", "--sessions", 240)
    source = tmp_path / "markets" / "CN_A"
    csv, profile = source / "market.csv", source / "profile.json"
    assert svc.preview(csv, profile)["count"] == 240
    output = svc.backtest(tmp_path / "runs", csv, profile, Config(initial_cash="1000000"), 20)
    assert output["verified"] and len(output["results"]) == 1
    assert svc.reopen(output["path"])["results"] == output["results"]
    roll = svc.rolling(tmp_path / "runs", csv, profile, 100, 60, 1)
    assert roll["verified"] and len(roll["report"]["folds"]) == 2
    assert svc.reopen_rolling(roll["path"]) == roll
    csv.write_text("bad")
    assert svc.reopen(output["path"])["verified"]


def test_desktop_transfer_freezes_manifest_and_replays(tmp_path):
    first = svc.transfer(tmp_path, None)
    second = svc.transfer(tmp_path, first["manifest"])
    assert second["report"] == first["report"]
    assert svc.reopen_transfer(second["path"]) == second
    assert first["manifest"] != second["manifest"]
    first["manifest"].write_text("{}")
    assert (
        svc.invoke("verify-transfer", second["path"] / "report.json", "--manifest", second["manifest"])["status"]
        == "VERIFIED"
    )
    assert svc.rolling(tmp_path, None, None, 100, 60, 1)["verified"]


def test_desktop_optional_cgk_resume_and_dedup(tmp_path):
    pytest.importorskip("agh_cgk")
    assert svc.learn(tmp_path, None, 2)["report"]["status"] == "partial"
    assert svc.learn(tmp_path, None, 2)["report"]["status"] == "screened"
    assert svc.learn(tmp_path, None, 0)["report"]["new_training_backtests"] == 0
    transfer = svc.transfer(tmp_path, None)
    args = (tmp_path, transfer["manifest"], transfer["path"] / "report.json")
    first = svc.learn_transfer(*args)
    assert first["report"]["new_training_receipts"] == 16
    assert svc.learn_transfer(*args)["report"]["new_training_receipts"] == 0
    # Change only a post-cutoff path. GUI journal still deduplicates the same peer training.
    from test_transfer import modified

    from evoquant.transfer import load_study

    data, _ = load_study(transfer["manifest"])
    changed = modified(data["US_EQUITY"], "future")
    spec = json.loads(transfer["manifest"].read_text())
    (transfer["path"] / spec["markets"]["US_EQUITY"]["csv"]).write_bytes(changed.snapshot.raw)
    new = svc.transfer(tmp_path, transfer["manifest"])
    next_receipt = svc.learn_transfer(tmp_path, new["manifest"], new["path"] / "report.json")
    assert next_receipt["path"] == first["path"]
    assert next_receipt["report"]["new_training_receipts"] == 0


def test_export_verified_fills_no_overwrite(tmp_path):
    import csv

    run = svc.backtest(tmp_path, None, None, Config(), 20)
    dest = tmp_path / "fills.csv"
    count = svc.export_fills(run["path"], dest)
    with dest.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert count == len(rows) == len(run["results"]["trend"]["fills"])
    assert count > 0
    assert rows[0]["price"] == run["results"]["trend"]["fills"][0]["price"]
    with pytest.raises(FileExistsError):
        svc.export_fills(run["path"], dest)
    (run["path"] / "results.json").write_text("{}")
    with pytest.raises(ValueError):
        svc.export_fills(run["path"], tmp_path / "invalid.csv")
    assert not (tmp_path / "invalid.csv").exists()


def test_desktop_expression_study_freezes_inputs_and_replays(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(synthetic().raw)
    expression = "close > sma(p_period) and momentum(5) > 0"
    report = svc.strategy_experiment(tmp_path / "runs", source, None, expression, '{"p_period":10}', Config())
    assert report["verified"] and report["report"]["strategy"]["warmup_closes"] == 10
    assert svc.reopen_strategy(report["path"]) == report
    study = svc.strategy_experiment(
        tmp_path / "runs", source, None, expression, '{"p_period":[5,10,20]}', Config(), study=True
    )
    assert study["verified"] and len(study["report"]["folds"]) == 2
    source.write_text("changed")
    assert svc.reopen_strategy(study["path"]) == study
    (study["path"] / "spec.json").write_text("{}")
    with pytest.raises(ValueError, match="配置"):
        svc.reopen_strategy(study["path"])
    with pytest.raises(ValueError):
        svc.strategy_experiment(tmp_path, None, None, "__import__('os')", "{}", Config())
    with pytest.raises(ValueError, match="重复"):
        svc.strategy_experiment(tmp_path, None, None, expression, '{"p_period":5,"p_period":10}', Config())


def test_desktop_robust_plateau_reopens(tmp_path):
    study = svc.strategy_experiment(
        tmp_path,
        None,
        None,
        "close > sma(p_period)",
        '{"p_period":[5,10,20]}',
        Config(),
        study=True,
        robust=True,
    )
    assert study["verified"]
    assert study["report"]["schema"] == "evoquant.expression-robust-study/1"
    assert svc.reopen_strategy(study["path"]) == study
