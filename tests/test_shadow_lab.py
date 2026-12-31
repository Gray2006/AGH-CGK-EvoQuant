import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.shadow_lab import explore
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def series():
    data = read(FIXTURE)
    data["train_size"] = 128
    data["bars"] = []
    for i in range(136):
        t = (datetime(2025, 1, 3, 8) - timedelta(days=135 - i)).isoformat() + "Z"
        data["bars"].append({"at": t, "available_at": t, "close": 100 + 2 * (i % 2) if i < 96 else 196 - i})
    return data


def test_rehearsal_switches_after_loss():
    data = series()
    report = explore(data)
    run = report["rehearsal"]
    assert run["initial"] == "direction" and run["final"] == "baseline"
    assert run["rollback"]["at"] == data["bars"][103]["at"]
    assert run["rollback"]["remaining"] == 24
    assert run["realized"]["signals"] == 7
    assert run["without_rollback"]["double_cost_bps"] < run["realized"]["double_cost_bps"] < 0
    assert not report["execution_enabled"] and not report["automatic_deployment"]
    for row in data["bars"][96:128]:
        row["close"] = 102 if row["close"] % 2 else 100
    stable = explore(data)
    assert stable["research_tasks"] == report["research_tasks"]
    assert stable["rehearsal"]["rollback"] is None


def test_budget_and_holm_family():
    data = series()
    for budget in range(4):
        result = explore(data, budget)
        assert result["tested"] == budget
        assert all(t["holm_p"] is None for t in result["research_tasks"][budget:])
        if budget:
            task = result["research_tasks"][0]
            assert task["holm_p"] == pytest.approx(3 * task["conditional_p"])
        else:
            assert result["rehearsal"]["final"] == "baseline"
    for value in (True, -1, 4):
        with pytest.raises(ValueError):
            explore(data, value)


def test_holdout_not_read():
    data = series()
    before = explore(data)
    data["bars"][128:] = [None] * 8
    assert explore(data) == before
    data["bars"][127]["available_at"] = "2026-01-01T00:00:00Z"
    with pytest.raises(ValueError):
        explore(data)


def test_cli_studio(tmp_path, capsys):
    action = "financial-shadow-lab"
    assert main([action, "--input", str(FIXTURE), "--budget", "1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["tested"] == 1 and result["rehearsal"]["initial"] == "baseline"
    ui = Studio2(tmp_path / "work")
    token = ui._tools._register_selection(action, "cognition_input", FIXTURE)["token"]
    result = ui.run_action(action, {"cognition_input": token, "lab_budget": "1"})
    assert result["ok"], result
    assert result["result"]["rows"][0]["实际检验"] == 1
