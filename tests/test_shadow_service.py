import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from evoquant import shadow_service as ops
from evoquant.cli import main
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def test_recovery_and_retry(tmp_path, monkeypatch):
    now = 1000
    monkeypatch.setattr(ops.time, "time", lambda: now)
    source = tmp_path / "feed.json"
    data = json.loads(FIXTURE.read_text())
    source.write_text(json.dumps(data))
    assert not ops.status(tmp_path)["enabled"]
    ops.enable(tmp_path, source, 10, 1)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: ops.tick(tmp_path), range(8)))
    assert {r["runs"] for r in results} == {1}
    report = ops.latest(tmp_path)
    assert report["budget"] == 1 and not report["execution_enabled"]
    now += 10
    assert ops.tick(tmp_path)["status"] == "unchanged"
    now += 10
    source.write_text("{")
    assert ops.tick(tmp_path)["next"] == now + 20
    assert ops.latest(tmp_path) == report
    data["source"] = "swapped"
    source.write_text(json.dumps(data))
    now += 20
    assert ops.tick(tmp_path)["failures"] == 2
    data["source"] = "synthetic-daily"
    req = data["cognition"]["request"]
    req.update(as_of="2025-01-04T08:00:00Z", matures_at="2025-01-05T08:00:00Z")
    data["bars"].append({"at": req["as_of"], "available_at": req["as_of"], "close": 104})
    source.write_text(json.dumps(data))
    now += 40
    state = ops.tick(tmp_path)
    assert (state["skipped"], state["failed_checks"], state["recoveries"]) == (1, 2, 1)
    assert state["runs"] == 2 and state["failures"] == 0 and state["decision"] == "retain_baseline"
    ops.disable(tmp_path)
    now += 60
    assert ops.tick(tmp_path)["status"] == "disabled"


def test_studio_and_cli(tmp_path, capsys):
    ui = Studio2(tmp_path)
    action = "shadow-service-enable"
    token = ui._tools._register_selection(action, "cognition_input", FIXTURE)["token"]
    result = ui.run_action(action, {"cognition_input": token})
    assert result["ok"], result
    assert "path" not in ops.status(tmp_path)
    assert main(["shadow-service", "tick", "--workspace", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["runs"] == 1
    reopened = Studio2(tmp_path)
    for mode in ("查看状态", "最近报告", "停用"):
        result = reopened.run_action("shadow-service-control", {"service_mode": mode})
        assert result["ok"] and result["result"]["rows"], result
    assert not ops.status(tmp_path)["enabled"]


def test_reject_invalid(tmp_path):
    with pytest.raises(ValueError):
        ops.enable(tmp_path, FIXTURE, 1)
    with pytest.raises(ValueError):
        ops.latest(tmp_path)


def test_resume_keeps_last_fingerprint(tmp_path):
    ops.enable(tmp_path, FIXTURE, 10, 1)
    first = ops.tick(tmp_path)
    ops.disable(tmp_path)
    ops.enable(tmp_path, FIXTURE, 20, 2)
    resumed = ops.tick(tmp_path)
    assert resumed["status"] == "unchanged" and resumed["runs"] == 1
    assert resumed["receipt"] == first["receipt"] and ops.latest(tmp_path)["budget"] == 1


def test_checkpoint_error_undoes_both_ledgers(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    folder = tmp_path / "studio2-managed"
    ops.enable(tmp_path, FIXTURE, 10, 1)
    with closing(sqlite3.connect(folder / "shadow-service.sqlite")) as db, db:
        db.execute("""CREATE TRIGGER block BEFORE UPDATE OF latest ON service
                      BEGIN SELECT RAISE(ABORT, 'checkpoint failed'); END""")
    failed = ops.tick(tmp_path)
    assert failed["status"] == "retry" and failed["runs"] == 0
    with pytest.raises(ValueError):
        ops.latest(tmp_path)
    for name in ("arena", "monitor"):
        with closing(sqlite3.connect(folder / f"shadow-{name}.sqlite")) as db:
            assert not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    with closing(sqlite3.connect(folder / "shadow-service.sqlite")) as db, db:
        db.execute("DROP TRIGGER block")
    monkeypatch.setattr(ops.time, "time", lambda: failed["next"])
    assert ops.tick(tmp_path)["runs"] == 1
    report = ops.latest(tmp_path)
    assert report["monitor"]["ledger"]["seq"] == report["arena"]["registration"]["seq"] == 1


def test_unsafe_journal_not_used(tmp_path):
    import sqlite3
    from contextlib import closing

    ops.enable(tmp_path, FIXTURE)
    with closing(sqlite3.connect(tmp_path / "studio2-managed/shadow-service.sqlite")) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    with pytest.raises(ValueError, match="rollback journals"):
        ops.tick(tmp_path)
    assert ops.status(tmp_path)["runs"] == 0
