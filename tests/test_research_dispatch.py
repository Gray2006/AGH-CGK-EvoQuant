import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from evoquant import financial_shadow, shadow_lab
from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.research_dispatch import CYCLE, dispatch
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def test_shared_computation_and_cli_studio(tmp_path, capsys):
    data = read(FIXTURE)
    with patch.object(financial_shadow, "_study", wraps=financial_shadow._study) as run:
        result = dispatch(CYCLE, data, workspace=tmp_path)
        assert run.call_count == 1
    assert result["lab"] == dispatch("financial-shadow-lab", data)
    assert result["arena"]["registration"]["receipt"] == dispatch("financial-shadow-arena", data)["receipt_id"]
    assert result["monitor"] == dispatch("financial-shadow-monitor", data, workspace=tmp_path)
    assert result["history"] == dispatch("financial-shadow-review", data, workspace=tmp_path)
    assert main([CYCLE, "--workspace", str(tmp_path), "--input", str(FIXTURE)]) == 0
    assert json.loads(capsys.readouterr().out) == result
    ui = Studio2(tmp_path)
    token = ui._tools._register_selection(CYCLE, "cognition_input", FIXTURE)["token"]
    response = ui.run_action(CYCLE, {"cognition_input": token, "lab_budget": "3"})
    assert response["ok"], response
    rows = response["result"]["rows"]
    assert rows[2]["登记序号"] == rows[2]["监控序号"] == 1
    assert rows[1]["实际检验"] == 3
    assert not result["execution_enabled"] and not result["automatic_deployment"]


def test_atomic_rollback_and_retry(tmp_path):
    data = read(FIXTURE)
    with (
        patch.object(shadow_lab, "_explore", side_effect=ValueError("injected")),
        pytest.raises(ValueError, match="injected"),
    ):
        dispatch(CYCLE, data, workspace=tmp_path)
    for name in ("arena", "monitor"):
        with closing(sqlite3.connect(tmp_path / f"studio2-managed/shadow-{name}.sqlite")) as db:
            assert not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    data["bars"][-1]["close"] = 99
    result = dispatch(CYCLE, data, workspace=tmp_path, budget=0)
    assert result["stages"]["lab"] == "no_budget" and result["lab"] is None
    assert result["decision"] == "review_only"
    assert result["arena"]["registration"]["seq"] == 1


def test_pause_overlap_and_permissions(tmp_path):
    data = read(FIXTURE)
    for row, price in zip(data["bars"][-8:], (107, 108, 109, 107, 109, 107, 109, 107), strict=True):
        row["close"] = price
    paused = dispatch(CYCLE, data, workspace=tmp_path)
    assert paused["decision"] == paused["stages"]["lab"] == "paused"
    assert paused["lab"] is None
    with pytest.raises(ValueError):
        dispatch(CYCLE, data, workspace=tmp_path, resume=True)
    data = read(FIXTURE)
    data["source"] = "renamed"
    data["bars"][-1]["close"] = 99
    overlap = dispatch(CYCLE, data, workspace=tmp_path)
    assert overlap["decision"] == "retain_baseline" and overlap["stages"]["lab"] == "overlap"
    assert overlap["lab"] is None and overlap["history"]["overlap_excluded"] == 1


def test_parallel_cycle(tmp_path):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: dispatch(CYCLE, read(FIXTURE), workspace=tmp_path), range(8)))
    assert len({report["receipt_id"] for report in results}) == 1
