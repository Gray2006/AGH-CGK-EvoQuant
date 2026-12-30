from pathlib import Path

from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.shadow_arena import arena
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def test_freeze_and_shared_dates():
    data = read(FIXTURE)
    original = arena(data)
    assert original["trial_count"] == 3
    assert original["frozen"]["challenger"] == "direction"
    assert original["decision"] == "retain_baseline"
    assert original["reasons"] == ["weak_current_edge"]
    assert original["trials"]["magnitude"]["reasons"]
    for trial in original["trials"].values():
        assert trial["holdout"]["count"] == 16 and trial["recent"]["count"] == 8
    for bar in data["bars"][32:]:
        bar["close"] = 105
    changed = arena(data)
    assert changed["frozen"] == original["frozen"]
    assert changed["freeze_id"] == original["freeze_id"]
    assert changed["receipt_id"] != original["receipt_id"]
    assert changed["trials"]["direction"]["fallbacks"] == 14  # The first flat return becomes a feature on the third forecast.
    assert "insufficient_support" in changed["reasons"]
    assert changed["decision"] == "retain_baseline"


def test_review_only_and_veto():
    data = read(FIXTURE)
    data["bars"][-1]["close"] = 99
    report = arena(data)
    assert report["decision"] == "review_only"
    assert not report["execution_enabled"] and not report["automatic_deployment"]
    data["cognition"]["risk"]["risk_budget_ok"] = False
    rejected = arena(data)
    assert rejected["decision"] == "retain_baseline" and "risk_budget_rejected" in rejected["reasons"]
    data["cognition"]["risk"]["estimated_cost_bps"] = 1000
    expensive = arena(data)
    assert expensive["freeze_id"] != report["freeze_id"]
    assert expensive["frozen"]["challenger"] is None


def test_short_training_no_selection():
    data = read(FIXTURE)
    data["train_size"] = 10
    report = arena(data)
    assert report["frozen"]["challenger"] is None
    assert report["frozen"]["training"]["baseline"]["brier"] is None
    assert "no_training_challenger" in report["reasons"]


def test_studio_and_cli(tmp_path):
    action = "financial-shadow-arena"
    args = [action, "--input", str(FIXTURE)]
    output = tmp_path / "arena.json"
    assert main([*args, "--out", str(output)]) == 0
    assert main([*args, "--verify", str(output)]) == 0
    output.write_bytes(output.read_bytes().replace(b"retain_baseline", b"review_only"))
    assert main([*args, "--verify", str(output)]) != 0
    ui = Studio2(tmp_path / "ui")
    token = ui._tools._register_selection(action, "cognition_input", FIXTURE)["token"]
    result = ui.run_action(action, {"cognition_input": token})
    assert result["ok"], result
    rows = result["result"]["rows"]
    assert rows[0]["挑战者"] == "方向" and rows[0]["结论"] == "保留基准"
    assert len({r["专家"] for r in rows if "专家" in r}) == 4
