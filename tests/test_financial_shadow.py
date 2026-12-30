import asyncio
from pathlib import Path

import pytest

from evoquant.cli import main
from evoquant.financial_cognition import ADVISORY, read
from evoquant.financial_shadow import TransitionModel, advise, study
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def test_frozen():
    data = read(FIXTURE)
    report = study(data)
    assert report["holdout"]["scored"] == 16
    assert report["holdout"]["brier"] < report["holdout"]["baseline_brier"]
    assert report["disposition"] == "abstain" and "weak_current_edge" in report["reasons"]
    assert not report["execution_enabled"] and not report["automatic_deployment"]
    data["bars"][-1]["close"] = 99
    revised = study(data)
    assert report["training_feedback"]["predictions"] == 14
    assert revised["training_feedback"] == report["training_feedback"]
    assert revised["training"] == report["training"]
    assert revised["holdout"]["counterexamples"]
    assert revised["disposition"] == "shadow_only"
    assert revised["receipt_id"] != report["receipt_id"]
    model = TransitionModel()
    model.advance(2, training=False)
    with pytest.raises(ValueError):
        model.advance(1, training=True)


@pytest.mark.parametrize("key,value", [("available_at", "2026-01-01T00:00:00Z"), ("close", 0),
                                        ("at", "2024-01-01T00:00:00Z")])
def test_invalid(key, value):
    data = read(FIXTURE)
    data["bars"][1][key] = value
    with pytest.raises(ValueError):
        study(data)


def test_advisory():
    data = read(FIXTURE)
    calls = []
    refs = ["p1"]

    def adapter(packet, budget):
        calls.append(packet)
        assert "bars" not in packet["shadow"] and budget == 500
        assert "future" not in {e["id"] for e in packet["evidence"]}
        return {"input_tokens": 100, "output_tokens": 20,
                "response": {"schema": ADVISORY, "receipt_id": packet["receipt_id"], "proposals": [
                    {"action": "inspect_evidence", "question": "核对趋势？", "evidence_ids": refs}]}}

    def request():
        return asyncio.run(advise(data, adapter, approved=True, token_budget=500))

    data["bars"][-1]["close"] = 99
    assert request()["model_calls"] == 0
    data["cognition"]["risk"]["risk_budget_ok"] = False
    assert asyncio.run(advise(data, adapter))["model_calls"] == 0
    assert not calls
    result = request()
    assert result["citations"]["p1"]["source"] == "fixture-price"
    assert "risk_budget_rejected" in calls[0]["reasons"]
    refs.clear()
    with pytest.raises(ValueError):
        request()
    refs.append("future")
    with pytest.raises(ValueError):
        request()


def test_cli_desktop(tmp_path):
    cmd = ["financial-cognition", "--input", str(FIXTURE)]
    output = str(tmp_path / "receipt.json")
    assert main([*cmd, "--out", output]) == main([*cmd, "--verify", output]) == 0
    ui = Studio2(tmp_path / "studio")
    token = ui._tools._register_selection("financial-cognition", "cognition_input", FIXTURE)["token"]
    result = ui.run_action("financial-cognition", {"cognition_input": token})
    assert result["ok"], result
    assert result["result"]["rows"][1]["有效留出"] == 16
    assert result["result"]["rows"][2]["近期监控"] == "observing"


def test_advisor_cannot_rewrite_local_source():
    data = read(FIXTURE)

    def adapter(packet, budget):
        fact = packet["evidence"][0]
        fact["source"] = "forged"
        return {"input_tokens": 10, "output_tokens": 20,
                "response": {"schema": ADVISORY, "receipt_id": packet["receipt_id"], "proposals": [
                    {"action": "inspect_evidence", "question": "核对来源？", "evidence_ids": [fact["id"]]}]}}

    result = asyncio.run(advise(data, adapter, approved=True, token_budget=100))
    assert all(row["source"] != "forged" for row in result["citations"].values())


def test_no_training_support():
    data = read(FIXTURE)
    data["train_size"] = 10
    result = study(data)
    assert result["forecast"] is None and result["holdout"]["brier"] is None
    assert "incomplete_holdout_coverage" in result["reasons"]
    assert result["disposition"] == "abstain"


def test_recent_deterioration_overrides_full_period_advantage():
    data = read(FIXTURE)
    for bar, price in zip(data["bars"][-8:], (107, 108, 109, 107, 109, 107, 109, 107), strict=True):
        bar["close"] = price
    result = study(data)
    hold = result["holdout"]
    assert hold["brier"] < hold["baseline_brier"] and hold["sum_double_cost_bps"] > 0
    assert result["monitor"]["status"] == "paused"
    assert result["reasons"] == ["recent_brier_degradation"]
    assert result["disposition"] == "abstain"
    assert result["route"] == "slow_research_requested"
    assert result["training"] == study(read(FIXTURE))["training"]


def test_batch_audit_refuses_corrupt_incremental_model(monkeypatch):
    original = TransitionModel.predict

    def corrupt(model):
        value = original(model)
        if value and model.frozen:
            value["p_up"] = .99
        return value

    monkeypatch.setattr(TransitionModel, "predict", corrupt)
    with pytest.raises(ValueError, match="forecast mismatch"):
        study(read(FIXTURE))


def test_audit_distribution_and_holdout_mismatch():
    from evoquant.shadow_audit import audit

    data = read(FIXTURE)
    result = study(data)
    bins = result["monitor"]["reliability"]
    assert [group["count"] for group in bins] == [8, 0, 0, 0, 8]
    assert bins[0]["observed_up"] == 0 and bins[-1]["observed_up"] == 1
    assert bins[1]["observed_up"] is None
    result["holdout"]["sum_double_cost_bps"] += 1
    with pytest.raises(ValueError, match="holdout mismatch"):
        audit(data["bars"], data["train_size"], result["estimated_cost_bps"], result["holdout"], result["forecast"])
