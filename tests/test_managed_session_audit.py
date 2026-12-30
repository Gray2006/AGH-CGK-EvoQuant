from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from evoquant import managed_exit_audit as exits
from evoquant import managed_risk_audit as risk
from evoquant import managed_session_audit as host
from evoquant.paper import JournalIntegrityError, PaperJournal
from evoquant.report import encoded

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def fixture():
    em, rm = exits.demo(), risk.demo()
    # Rebound after the partial exit: the original pending intent must survive.
    em["rows"][7]["quotes"]["DEMO-A"]["close_price"] = 1120
    em["rows"][8]["quotes"]["DEMO-A"]["open_price"] = 1130
    em["rows"][8]["quotes"]["DEMO-A"]["close_price"] = 1140
    for row in rm["rows"][len(em["rows"]):]:
        q = deepcopy(em["rows"][-1]["quotes"])
        q["DEMO-A"]["close_available_at"] = row["available_at"]
        q["DEMO-A"]["source_sha256"] = row["source_sha256"]
        em["rows"].append({**{k: row[k] for k in ("session", "open_at", "close_at")}, "quotes": q})
    config = {"schema": host.SCHEMA, "exit_policy": {k: v for k, v in em.items() if k != "rows"},
              "risk_policy": {k: v for k, v in rm.items() if k != "rows"}}
    return config, [{"exit": e, "risk": r} for e, r in zip(em["rows"], rm["rows"], strict=True)]


def cli(*args):
    return json.loads(subprocess.check_output([sys.executable, "-m", "evoquant.managed_session_audit",
                                              *map(str, args)], env=ENV))


def jsonfile(path, value):
    path.write_bytes(encoded(value))
    return path


def test_one_session_at_a_time_rebound_and_risk_state_across_processes(tmp_path):
    c, rows = fixture()
    policy = jsonfile(tmp_path / "policy.json", c)
    path1, path2 = tmp_path / "continuous.sqlite", tmp_path / "restarted.sqlite"
    uninterrupted = host.ManagedSessionAudit.create(path1, c, rows[0])
    # Each child sees ONLY the current realized observation file and persisted db.
    incoming = tmp_path / "incoming.json"
    result = cli("create", "--db", path2, "--policy", policy, "--observation", jsonfile(incoming, rows[0]))
    assert result == uninterrupted.status()
    receipts = [result["last"]]
    for row in rows[1:]:
        expected = uninterrupted.advance(row)
        actual = cli("advance", "--db", path2, "--observation", jsonfile(incoming, row))
        assert actual == expected
        receipts.append(actual["receipt"])
    assert cli("status", "--db", path2) == uninterrupted.status()
    assert all(receipts[i]["previous_sha256"] == receipts[i - 1]["receipt_sha256"] for i in range(1, len(receipts)))
    pending, partial, filled = (receipts[i]["decisions"][0] for i in (6, 7, 8))
    assert pending["after_lots"] == 10 and partial["after_lots"] == 6 and filled["after_lots"] == 0
    assert pending["intent_id"] == partial["intent_id"] == filled["intent_id"]
    assert filled["signal"]["observed_close"] == 1120 and filled["signal"]["reasons"] == []
    assert receipts[8]["cumulative_fees"] == 15
    assert result["ledger"]["state"]["settled_cash"] == 9995  # first session seed, no exit
    assert cli("status", "--db", path2)["ledger"]["state"]["settled_cash"] == 9995 + 4*950 + 6*1130 - 10
    assert any(r["risk"]["upgrade_streak"] > 0 for r in receipts)
    assert any(r["risk"]["reason"] == "confirmed_step_upgrade" for r in receipts)
    assert receipts[-1]["risk"]["latched_stop"]
    assert all(not r["risk"]["new_exposure_allowed"] for r in receipts if r["risk"]["latched_stop"])
    oracle, risk_oracle = host._reports(c, rows)
    assert [r["risk"] for r in receipts] == risk_oracle["recommendations"]
    assert cli("status", "--db", path2)["ledger"]["state"] == oracle["final_state"]


def test_real_process_kill_before_after_commit_at_partial_and_resume_without_event_group(tmp_path):
    c, rows = fixture()
    db = tmp_path / "lost.sqlite"
    h = host.ManagedSessionAudit.create(db, c, rows[0])
    for row in rows[1:7]:
        h.advance(row)
    start = h.status()
    current = jsonfile(tmp_path / "partial-observation.json", rows[7])
    script = """
import json, os, sys
from pathlib import Path
from evoquant.managed_session_audit import ManagedSessionAudit
if sys.argv[3] == 'before':
    orig = ManagedSessionAudit._append
    def wrapped(*args):
        orig(*args)
        os._exit(73)
    ManagedSessionAudit._append = staticmethod(wrapped)
ManagedSessionAudit(Path(sys.argv[1])).advance(json.loads(Path(sys.argv[2]).read_bytes()))
os._exit(74)
"""
    for mode, code in (("before", 73), ("after", 74)):
        process = subprocess.run([sys.executable, "-c", script, str(db), str(current), mode], env=ENV, check=False)
        assert process.returncode == code
        if mode == "before":
            assert host.ManagedSessionAudit(db).status() == start
    partial = host.ManagedSessionAudit(db).status()
    assert partial["last"]["decisions"][0]["after_lots"] == 6
    assert cli("advance", "--db", db, "--observation", current)["replayed"]
    assert host.ManagedSessionAudit(db).status() == partial
    final = cli("advance", "--db", db, "--observation", jsonfile(tmp_path / "next.json", rows[8]))
    assert final["receipt"]["decisions"][0]["intent_id"] == partial["last"]["decisions"][0]["intent_id"]
    assert final["receipt"]["decisions"][0]["after_lots"] == 0


@pytest.mark.parametrize("sql", [
    "DELETE FROM managed_config",
    "DELETE FROM managed_sessions WHERE seq=3",
    "UPDATE managed_sessions SET receipt='{}' WHERE seq=2",
    "UPDATE managed_sessions SET observation='{}' WHERE seq=2",
    "UPDATE account SET head='bad'",
])
def test_bad_checkpoint_fails_closed_and_does_not_mutate_ledger(tmp_path, sql):
    c, rows = fixture()
    db = tmp_path / "bad.sqlite"
    h = host.ManagedSessionAudit.create(db, c, rows[0])
    for row in rows[1:3]:
        h.advance(row)
    with sqlite3.connect(db) as conn:
        conn.execute(sql)
    before = db.read_bytes()
    with pytest.raises(JournalIntegrityError):
        h.advance(rows[3])
    assert db.read_bytes() == before
    with pytest.raises(JournalIntegrityError):
        h.status()


def test_retry_conflict_old_observation_and_bound_journal(tmp_path):
    c, rows = fixture()
    db = tmp_path / "retry.sqlite"
    h = host.ManagedSessionAudit.create(db, c, rows[0])
    latest = h.advance(rows[1])
    before = h.status()
    assert h.advance(rows[1]) == {**latest, "replayed": True}
    assert h.advance(rows[0])["replayed"]
    changed = deepcopy(rows[0])
    changed["exit"]["quotes"]["DEMO-A"]["open_price"] = 12
    with pytest.raises(ValueError, match="conflicts"):
        h.advance(changed)
    with pytest.raises(ValueError, match="frozen"):
        PaperJournal(db).apply({"id": "external-advance", "action": "advance"})
    assert h.status() == before
    with pytest.raises(FileExistsError):
        host.ManagedSessionAudit.create(db, c, rows[0])


def test_session_time_mismatch_and_no_future_close_effect(tmp_path):
    c, rows = fixture()
    a = host.ManagedSessionAudit.create(tmp_path / "a.sqlite", c, rows[0])
    b = host.ManagedSessionAudit.create(tmp_path / "b.sqlite", c, rows[0])
    for row in rows[1:6]:
        a.advance(row)
        b.advance(row)
    changed = deepcopy(rows[6])
    changed["exit"]["quotes"]["DEMO-A"]["close_price"] = 1
    changed["risk"]["closes"]["DEMO-A"] = "1"
    one, two = a.advance(rows[6])["receipt"], b.advance(changed)["receipt"]
    for field in ("decisions", "risk", "state_after", "ledger_state_sha256", "event_group_sha256"):
        assert one[field] == two[field]
    assert one["observation_sha256"] != two["observation_sha256"]
    wrong = deepcopy(rows[7])
    wrong["risk"]["session"] = rows[8]["risk"]["session"]
    before = a.status()
    with pytest.raises(ValueError, match="boundaries"):
        a.advance(wrong)
    assert a.status() == before


def test_invalid_initial_configuration_does_not_create_account(tmp_path):
    c, rows = fixture()
    c["risk_policy"]["symbols"] = ["DEMO-B", "DEMO-C"]
    db = tmp_path / "no.sqlite"
    with pytest.raises(ValueError):
        host.ManagedSessionAudit.create(db, c, rows[0])
    assert not db.exists()


def test_two_processes_same_observation_exactly_one_commit(tmp_path):
    c, rows = fixture()
    db = tmp_path / "concurrent.sqlite"
    h = host.ManagedSessionAudit.create(db, c, rows[0])
    path = jsonfile(tmp_path / "row.json", rows[1])
    cmd = [sys.executable, "-m", "evoquant.managed_session_audit", "advance", "--db", str(db),
           "--observation", str(path)]
    processes = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV) for _ in range(2)]
    results = []
    for process in processes:
        out, err = process.communicate(timeout=30)
        assert process.returncode == 0, err
        results.append(json.loads(out))
    assert sorted(result["replayed"] for result in results) == [False, True]
    assert results[0]["receipt"] == results[1]["receipt"]
    assert h.status()["sessions"] == 2


def test_pending_intent_and_floor_survive_missing_close(tmp_path):
    c, rows = fixture()
    h = host.ManagedSessionAudit.create(tmp_path / "missing.sqlite", c, rows[0])
    for row in rows[1:7]:
        h.advance(row)
    before = h.status()["last"]["decisions"][0]
    row = deepcopy(rows[7])
    row["exit"]["quotes"]["DEMO-A"].update(close_quality="missing", close_price=None,
                                           close_available_at=None, source_sha256=None)
    h.advance(row)
    result = h.advance(rows[8])["receipt"]["decisions"][0]
    assert result["signal"] is None
    assert result["trailing_floor"] == before["trailing_floor"]
    assert result["intent_id"] == before["intent_id"]
    assert result["after_lots"] == 0
