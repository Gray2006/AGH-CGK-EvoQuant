"""Desktop user entry point and real process interruption, not just mocked task states."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evoquant.desktop_task_log import DesktopTaskLog
from evoquant.studio2 import Studio2
from evoquant.studio2_tools import LocalTools


def test_desktop_history_persists_without_replaying(tmp_path):
    b = Studio2(tmp_path)
    assert b.state()["tasks"] == []
    result = b.run_action("backtest", {})
    assert result["ok"]
    run = result["result"]["data"]["path"]
    assert b.state()["tasks"][0]["run"] == run
    assert b.state()["tasks"][0]["status"] == "完成"
    assert not b.run_action("backtest", {"lookback": "999"})["ok"]
    db = tmp_path / "studio2-managed/desktop-task-history.sqlite"
    h = hashlib.sha256(db.read_bytes()).hexdigest()
    new = Studio2(tmp_path)
    assert new.state()["snapshots"] == {}  # no automatic result acceptance
    tasks = new.state()["tasks"]
    assert [t["status"] for t in tasks] == ["失败", "完成"]
    result = new.run_action("task-history", {"limit": "10"})
    assert result["ok"] and result["result"]["rows"][1]["报告标识"] == run
    assert hashlib.sha256(db.read_bytes()).hexdigest() == h  # read only, no recursive logging
    assert new.run_action("replay", {"run": run})["ok"]
    assert new.state()["snapshots"]["GENERIC"]["run"] == run


def test_real_process_interruption_does_not_rerun(tmp_path):
    root = Path(__file__).resolve().parents[1]
    command = [
        sys.executable, "-c",
        ("from pathlib import Path; import os, sys; "
         "from evoquant.desktop_task_log import DesktopTaskLog; "
         "DesktopTaskLog(Path(sys.argv[1])).begin('backtest','中断研究'); os._exit(17)"),
        str(tmp_path),
    ]
    env = dict(os.environ, PYTHONPATH=str(root / "src"))
    process = subprocess.run(command, env=env, timeout=15, check=False)
    assert process.returncode == 17
    b = Studio2(tmp_path)
    assert b.state()["tasks"][0]["status"] == "待核对"
    assert not b.reports()
    assert b.state()["snapshots"] == {}
    assert b.run_action("task-history", {})["result"]["rows"][0]["状态"] == "待核对"


def test_other_session_cannot_finish_another_live_task(tmp_path):
    one, two = DesktopTaskLog(tmp_path), DesktopTaskLog(tmp_path)
    task = one.begin("backtest", "并发研究")
    assert one.recent()[0]["status"] == "运行中"
    assert two.recent()[0]["status"] == "待核对"  # not declared crashed
    with pytest.raises(ValueError):
        two.finish(task, success=True)
    assert one.recent()[0]["status"] == "运行中"
    one.finish(task, success=True)
    assert two.recent()[0]["status"] == "完成"
    with pytest.raises(ValueError):
        one.finish(task, success=False)


def test_corrupt_log_preserved_and_no_new_engine_execution(tmp_path):
    folder = tmp_path / "studio2-managed"
    folder.mkdir()
    db = folder / "desktop-task-history.sqlite"
    data = b"not a sqlite database"
    db.write_bytes(data)
    b = Studio2(tmp_path)
    assert b.state()["task_history_warning"]
    assert not b.run_action("backtest", {})["ok"]
    assert db.read_bytes() == data and not b.reports()


def test_finish_failure_keeps_result_and_leaves_uncertain_receipt(tmp_path, monkeypatch):
    b = Studio2(tmp_path)
    import sqlite3

    def fail(*args, **kwargs):
        # The real logger normally drops active state in finally.
        b._task_log._active.discard(args[0])
        raise sqlite3.OperationalError("disk unavailable")

    monkeypatch.setattr(b._task_log, "finish", fail)
    result = b.run_action("backtest", {})
    assert result["ok"] and result["journal_warning"]
    assert b.state()["snapshots"]["GENERIC"]
    assert Studio2(tmp_path).state()["tasks"][0]["status"] == "待核对"


def test_latest_run_selector_order_is_temporal_not_uuid(tmp_path):
    newer = tmp_path / ("backtest-" + "0" * 32)
    older = tmp_path / ("backtest-" + "f" * 32)
    newer.mkdir()
    older.mkdir()
    os.utime(older, ns=(100_000_000_000, 100_000_000_000))
    os.utime(newer, ns=(200_000_000_000, 200_000_000_000))
    assert LocalTools(tmp_path).runs() == [newer.name, older.name]
