from dataclasses import replace
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.data import FIELDS, parse, synthetic
from evoquant.engine import Config
from evoquant.walkforward import Fold, expanding_plan, verify_walkforward, walkforward


def test_frozen_walkforward_counts_and_double_cost():
    snapshot = synthetic()
    result = walkforward(snapshot, source="synthetic")
    assert len(result["folds"]) == 2
    assert result["training_trials"] == 8
    assert result["test_backtests"] == 16
    assert result["automatic_deployment"] is False
    assert result["model_calls"] == result["model_tokens"] == 0
    assert len(result["dates"]) == 120
    assert len(set(result["dates"])) == 120
    assert result["stress_config"]["fee_fixed"] == "2"
    assert result["stress_config"]["fee_bps"] == "10"
    assert result["stress_config"]["slippage_bps"] == "20"
    for fold in result["folds"]:
        assert fold["train_last"] < fold["test_first"]
        assert fold["train_end"] <= fold["test_start"] - 1
        assert set(fold["training"]) == {"5", "10", "20", "40"}
        assert len(fold["test"]["base"]["paired_excess_returns"]) == 60
    assert verify_walkforward(snapshot, result)


def test_external_plan_is_checked_not_trusted():
    snapshot = synthetic()
    plan = (Fold(100, 101, 165), Fold(164, 165, 240))
    result = walkforward(snapshot, plan=plan)
    assert result["plan"][-1]["test_end"] == 240
    for invalid in (
        (Fold(101, 101, 165), Fold(164, 165, 240)),  # no purge gap
        (Fold(100, 101, 180), Fold(164, 165, 240)),  # overlapping tests
        (Fold(100, 101, 165), Fold(164, 165, 241)),  # outside data
        (Fold(10, 11, 80), Fold(100, 101, 240)),  # insufficient warmup
        (Fold(100, 101, 165),),  # single fold
    ):
        with pytest.raises(ValueError):
            walkforward(snapshot, plan=invalid)


def test_future_mutation_does_not_change_earlier_fold_or_later_training_selection():
    original = synthetic()
    plan = expanding_plan(len(original.bars))
    rows = [",".join(FIELDS)]
    for i, b in enumerate(original.bars):
        scale = Decimal(3) if i >= plan[-1].test_start else Decimal(1)
        rows.append(f"{b.day},{b.open * scale},{b.close * scale},{b.volume},1")
    changed = parse(("\n".join(rows) + "\n").encode())
    a, b = [walkforward(s, plan=plan) for s in (original, changed)]
    assert a["folds"][0] == b["folds"][0]
    assert a["folds"][1]["training"] == b["folds"][1]["training"]
    assert a["folds"][1]["selected_lookback"] == b["folds"][1]["selected_lookback"]


def test_audit_rejects_modified_numeric_result():
    data = synthetic()
    result = walkforward(data)
    result["folds"][0]["test"]["base"]["metrics"]["candidate"]["fees"] = "0.01"
    assert not verify_walkforward(data, result)


def test_invalid_stress_config_does_not_silently_omit_scenario():
    with pytest.raises(ValueError, match="fee_bps"):
        walkforward(synthetic(), config=replace(Config(), fee_bps="600"))


def test_cli_model_free_and_no_overwrite(tmp_path, capsys):
    import json

    target = tmp_path / "report.json"
    assert main(["walkforward", "--out", str(target)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SIMULATED"
    assert main(["verify-walkforward", str(target)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "VERIFIED"
    assert main(["walkforward", "--out", str(target)]) == 2
