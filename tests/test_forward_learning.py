import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta

import pytest

from evoquant.cli import main
from evoquant.public_history import record, verify
from evoquant.studio2 import Studio2


def rows(n, break_at=None):
    return [
        (
            (date(2016, 1, 1) + timedelta(days=i)).isoformat(),
            105.0 - (i - break_at) * 0.1 if break_at is not None and i >= break_at else 100.0 + 2 * (i % 2),
        )
        for i in range(n)
    ]


def append(root, items):
    return record(root, "AAPL", items, 0, "a" * 64)


def test_freeze_and_replay(tmp_path):
    first = append(tmp_path, rows(96))
    for n in (98, 117, 156, 175, 205, 206, 241, 316):
        current = append(tmp_path, rows(n))
        assert first["diagnostics"] == current["diagnostics"]
        assert verify(tmp_path, "AAPL")["forward"] == current["forward"]
    assert current["forward"]["completed_windows"] == 2
    assert [m["scored"] for m in current["forward"]["models"]] == [100, 20]
    assert all(m["rollback"] is None for m in current["forward"]["models"])
    assert append(tmp_path, rows(316))["appended"] == 0


def test_rollback_after_window_and_no_retraining(tmp_path):
    append(tmp_path, rows(96))
    before = append(tmp_path, rows(205, 156))["forward"]
    assert not any(m["rollback"] for m in before["models"])
    after = append(tmp_path, rows(206, 156))["forward"]
    assert all(m["rollback"] for m in after["models"])
    final = append(tmp_path, rows(316, 156))["forward"]
    assert [m["updates"] for m in final["models"]] == [49, 9]
    assert final == verify(tmp_path, "AAPL")["forward"]
    assert all(m["status"] == "frozen_reference" for m in final["models"])


def test_concurrent_update_and_corrupt_state(tmp_path):
    append(tmp_path, rows(96))
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: append(tmp_path, rows(206)), range(6)))
    assert sum(r["appended"] for r in results) == 110
    assert len({r["forward"]["state_id"] for r in results}) == 1
    with closing(sqlite3.connect(tmp_path / "studio2-managed/public-history.sqlite")) as db, db:
        db.execute("UPDATE forward_models SET payload='{}'")
    with pytest.raises(ValueError, match="checksum"):
        append(tmp_path, rows(207))
    with pytest.raises(ValueError, match="checksum"):
        verify(tmp_path, "AAPL")


def test_migration_and_offline_entrypoints(tmp_path, capsys):
    folder = tmp_path / "studio2-managed"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "public-history.sqlite")) as db, db:
        db.execute("CREATE TABLE quotes(symbol TEXT,day TEXT,price REAL,PRIMARY KEY(symbol,day))")
        for symbol in ("AAPL", "USDJPY"):
            db.executemany("INSERT INTO quotes VALUES(?,?,?)", [(symbol, *row) for row in rows(100)])
    assert append(tmp_path, rows(120))["forward"]["new_observations"] == 20
    assert verify(tmp_path, "USDJPY")["forward"]["new_observations"] == 0
    assert main(["public-history", "--symbol", "AAPL", "--workspace", str(tmp_path), "--verify-local"]) == 0
    assert json.loads(capsys.readouterr().out)["verified"]
    result = Studio2(tmp_path).run_action("public-history", {"history_mode": "离线复验", "history_symbol": "AAPL"})
    assert result["ok"] and result["result"]["rows"][0]["处理"] == "离线复验通过"


def test_restart_after_rollback_is_research_only(tmp_path):
    append(tmp_path, rows(96))
    series = rows(206, 156) + rows(426)[206:]
    first = append(tmp_path, series[:206])["forward"]
    early = append(tmp_path, series[:315])["forward"]["restart_trials"]
    assert early["windows"] == first["restart_trials"]["windows"]
    assert early["remaining"] == 1
    final = append(tmp_path, series)["forward"]
    assert final == verify(tmp_path, "AAPL")["forward"]
    assert all(m["status"] == "frozen_reference" for m in final["models"])
    trials = final["restart_trials"]
    assert not trials["deployment_allowed"]
    assert trials["windows"][0] == early["windows"][0]
    for i, review in enumerate(trials["review"]):
        assert review["improved"] == 2 and review["evidence"] == "mixed"
        assert trials["windows"][0]["scores"][i]["brier"] == first["models"][i]["brier"]
        assert trials["windows"][1]["scores"][i] == {**trials["windows"][2]["scores"][i], "end": series[315][0]}
