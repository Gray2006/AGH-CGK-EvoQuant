import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.shadow_ledger import track
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def degraded():
    data = read(FIXTURE)
    for bar, price in zip(data["bars"][-8:], (107, 108, 109, 107, 109, 107, 109, 107), strict=True):
        bar["close"] = price
    return data


def extend(data, count):
    req = data["cognition"]["request"]
    for _ in range(count):
        req["as_of"] = req["matures_at"]
        req["matures_at"] = (datetime.fromisoformat(req["as_of"]) + timedelta(days=1)).isoformat()
        data["bars"].append(
            {
                "at": req["as_of"],
                "available_at": req["as_of"],
                "close": 109 if data["bars"][-1]["close"] == 107 else 107,
            }
        )


def test_pause_reopen_review_and_replay(tmp_path):
    path = tmp_path / "monitor.sqlite"
    data = degraded()
    first = track(data, path)
    assert first["ledger"]["action"] == "pause"
    assert first == track(data, path)
    extend(data, 6)
    with pytest.raises(ValueError, match="eight fresh"):
        track(data, path, resume=True)
    extend(data, 2)
    waiting = track(data, path)
    assert waiting["monitor"]["status"] == "observing"
    assert waiting["reasons"] == ["persistent_pause"]
    assert waiting["disposition"] == "abstain"
    with pytest.raises(ValueError):
        track(degraded(), path, resume=True)
    passed = track(data, path, resume=True)
    assert passed == track(data, path, resume=True)
    assert passed["ledger"]["seq"] == 3
    assert passed["disposition"] == "shadow_only"
    assert not passed["execution_enabled"] and not passed["automatic_deployment"]


def test_scope_history_and_integrity(tmp_path):
    path = tmp_path / "monitor.sqlite"
    data = degraded()
    track(data, path)
    other = read(FIXTURE)
    other["cognition"]["request"]["instrument"] = "DEMO-B"
    assert track(other, path)["ledger"]["paused_at"] is None
    extend(data, 8)
    data["bars"][1]["close"] += 0.1
    with pytest.raises(ValueError, match="unchanged history"):
        track(data, path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE shadow_events SET payload='{}'")
    with pytest.raises(ValueError, match="checksum"):
        track(degraded(), path)


def test_concurrent_observation(tmp_path):
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(lambda _: track(degraded(), tmp_path / "ledger"), range(8)))
    assert {r["ledger"]["seq"] for r in reports} == {1}


def test_desktop_restart_and_cli(tmp_path, capsys):
    source = tmp_path / "series.json"
    data = degraded()
    action = "financial-shadow-monitor"
    for seq in (1, 2):
        source.write_text(json.dumps(data))
        ui = Studio2(tmp_path / "work")
        token = ui._tools._register_selection(action, "cognition_input", source)["token"]
        result = ui.run_action(action, {"cognition_input": token, "monitor_mode": "记录观察"})
        assert result["ok"], result
        row = result["result"]["rows"][2]
        assert row["跨会话状态"] == "已暂停" and row["记录序号"] == seq
        extend(data, 8)
    assert (
        main(
            [
                action,
                "--input",
                str(source),
                "--db",
                str(tmp_path / "work/studio2-managed/shadow-monitor.sqlite"),
                "--resume",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["ledger"]["action"] == "resume"


def test_risk_veto_cannot_be_overridden(tmp_path):
    path = tmp_path / "monitor.sqlite"
    data = degraded()
    track(data, path)
    extend(data, 8)
    data["cognition"]["risk"]["risk_budget_ok"] = False
    with pytest.raises(ValueError, match="resume requires"):
        track(data, path, resume=True)
    result = track(data, path)
    assert "risk_budget_rejected" in result["reasons"]
    assert "persistent_pause" in result["reasons"]
    assert not result["execution_enabled"]
