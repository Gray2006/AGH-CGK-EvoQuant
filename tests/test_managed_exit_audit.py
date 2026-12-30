from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from evoquant import managed_exit_audit as x
from evoquant.paper import PaperJournal
from evoquant.report import digest, encoded

ROOT = Path(__file__).resolve().parents[1]


def decisions(report):
    return [s["decisions"][0] for s in report["sessions"]]


def test_pending_suspend_partial_exit_and_fees_reconcile(tmp_path):
    m = x.demo()
    r = x.build(m)
    d = decisions(r)
    assert d[6]["execution_status"] == "blocked_missing_or_suspended_open"
    assert d[6]["exit_intent"]["primary_reason"] == "hard_stop"
    assert set(d[6]["exit_intent"]["reasons"]) == {"hard_stop", "trailing_stop"}
    assert d[6]["after_lots"] == 10
    assert d[7]["execution_status"] == "partially_filled" and d[7]["after_lots"] == 6
    assert d[8]["execution_status"] == "filled" and d[8]["after_lots"] == 0
    assert d[6]["exit_intent"] == d[7]["exit_intent"] == d[8]["exit_intent"]
    s = x.replay_to_new_journal(m, r, tmp_path / "demo.sqlite")
    assert s["state"] == r["final_state"]
    assert s["state"]["settled_cash"] == 20000 - 10000 - 5 + 4 * 950 - 5 + 6 * 1090 - 5
    assert s["state"]["positions"] == {"DEMO-A": 0}
    with pytest.raises(FileExistsError):
        x.replay_to_new_journal(m, r, tmp_path / "demo.sqlite")


def test_future_close_and_delayed_close_do_not_enter_earlier_signal():
    m = x.demo()
    before = x.build(m)
    changed = deepcopy(m)
    changed["rows"][5]["quotes"]["DEMO-A"].update(close_price=200, source_sha256="9" * 64)
    assert before["sessions"][:6] == x.build(changed)["sessions"][:6]
    m["rows"][5]["quotes"]["DEMO-A"]["close_available_at"] = m["rows"][7]["close_at"]
    changed = deepcopy(m)
    changed["rows"][5]["quotes"]["DEMO-A"]["close_price"] = 200
    a, b = [x.build(v)["sessions"] for v in (m, changed)]
    assert a[:8] == b[:8]
    assert a[6]["decisions"][0]["execution_status"] == "unassessed"
    assert a[7]["decisions"][0]["execution_status"] == "unassessed"
    assert a[8]["decisions"][0]["signal_quality"] == "complete_close_history"


def test_dynamic_trailing_uses_prior_volatility_and_never_relaxes():
    r = decisions(x.build(x.demo()))
    sigs = [d["signal"] for d in r if d["signal"]]
    assert {q["distance_mode"] for q in sigs} == {"warmup_fixed", "dynamic_prior_volatility"}
    assert all(Decimal("0.04") <= Decimal(q["distance"]) <= Decimal("0.15") for q in sigs)
    thresholds = [Decimal(q["thresholds"]["trailing_stop"]) for q in sigs]
    assert thresholds == sorted(thresholds)


def test_take_profit_at_next_open_not_trigger_close_and_no_fake_fill():
    m = x.demo()
    m["positions"][0]["take_profit"] = "0.04"
    r = decisions(x.build(m))
    assert not r[2]["exit_intent"]
    assert "take_profit" in r[3]["exit_intent"]["reasons"]
    assert r[3]["fill_price"] == m["rows"][3]["quotes"]["DEMO-A"]["open_price"]
    assert r[3]["fill_price"] != r[3]["signal"]["observed_close"]
    assert all(d["execution_status"] == "position_closed" for d in r[4:])


def test_fee_cap_rejects_unsustainable_partial_fill():
    m = x.demo()
    m["positions"][0]["sell_fee"] = 5000
    r = decisions(x.build(m))
    assert r[7]["execution_status"] == "blocked_fee_exceeds_proceeds" and r[7]["after_lots"] == 10
    assert r[8]["execution_status"] == "filled"


@pytest.mark.parametrize("mutate", [
    lambda m: m["positions"][0].update(dynamic="yes"),
    lambda m: m["positions"][0].update(trailing_min="0.16"),
    lambda m: m["positions"][0].update(lots=True),
    lambda m: m.update(cash=1),
    lambda m: m["rows"][1]["quotes"]["DEMO-A"].update(close_available_at="2024-01-02T10:00:00Z"),
    lambda m: m["rows"][1]["quotes"]["DEMO-A"].update(open_quality="suspended"),
    lambda m: m["rows"][1]["quotes"]["DEMO-A"].update(close_quality="stale"),
])
def test_invalid_contracts_fail_closed(mutate):
    m = x.demo()
    mutate(m)
    with pytest.raises(ValueError):
        x.build(m)


def test_multiasset_shared_cash_and_replay(tmp_path):
    m = x.demo()
    p = deepcopy(m["positions"][0])
    p.update(symbol="DEMO-B", lots=5)
    m["positions"].append(p)
    for r in m["rows"]:
        q = deepcopy(r["quotes"]["DEMO-A"])
        q["source_sha256"] = "b" * 64
        r["quotes"]["DEMO-B"] = q
    r = x.build(m)
    j = x.replay_to_new_journal(m, r, tmp_path / "multi.sqlite")
    assert j["state"]["positions"] == {"DEMO-A": 0, "DEMO-B": 0}
    assert j["state"] == r["final_state"]


def test_exact_report_verify_tamper_no_new_journal(tmp_path):
    m = x.demo()
    r = x.build(m)
    tampered = deepcopy(r)
    tampered["sessions"][7]["decisions"][0]["fill_lots"] = 10
    p = tmp_path / "not-created.sqlite"
    with pytest.raises(ValueError, match="mismatch"):
        x.replay_to_new_journal(m, tampered, p)
    assert not p.exists()


def test_actual_process_loss_before_and_after_atomic_commit(tmp_path):
    m = x.demo()
    r = x.build(m)
    p = tmp_path / "interruption.sqlite"
    j = PaperJournal.create(p, currency=m["currency"], cash=m["cash"])
    j.apply_many(r["seed_events"])
    for s in r["sessions"][:7]:
        j.apply_many(s["events"])
    start = j.status()
    group = r["sessions"][7]["events"]
    path = tmp_path / "group.json"
    path.write_bytes(encoded(group))
    cmd = '''import json, os, sys
from pathlib import Path
from evoquant.paper import PaperJournal
j=PaperJournal(Path(sys.argv[1])); group=json.loads(Path(sys.argv[2]).read_bytes())
if sys.argv[3]=='before':
    original=PaperJournal._append
    def wrapped(*args):
        original(*args)
        os._exit(73)
    PaperJournal._append=staticmethod(wrapped)
j.apply_many(group)
os._exit(74)
'''
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    before = subprocess.run([sys.executable, "-c", cmd, str(p), str(path), "before"], env=env, check=False)
    assert before.returncode == 73 and PaperJournal(p).status() == start
    after = subprocess.run([sys.executable, "-c", cmd, str(p), str(path), "after"], env=env, check=False)
    assert after.returncode == 74
    saved = PaperJournal(p).status()
    assert digest(encoded(saved["state"])) == r["sessions"][7]["state_sha256"]
    assert all(q["replayed"] for q in PaperJournal(p).apply_many(group))
    assert PaperJournal(p).status() == saved
    PaperJournal(p).apply_many(r["sessions"][8]["events"])
    assert PaperJournal(p).status()["state"] == r["final_state"]


def test_cli_and_exact_fresh_journal(tmp_path):
    m, r, j = [tmp_path / f for f in ("manifest.json", "report.json", "account.sqlite")]
    x.main(["--demo-out", str(m)])
    x.main(["--manifest", str(m), "--out", str(r)])
    x.main(["--manifest", str(m), "--verify", str(r), "--journal", str(j)])
    assert PaperJournal(j).status()["state"] == json.loads(r.read_bytes())["final_state"]


def test_session_receipts_do_not_repeat_growing_order_history():
    r = x.build(x.demo())
    for session in r["sessions"]:
        assert set(session["state_after"]) == set(x.STATE_SUMMARY_KEYS)
        assert len(session["state_sha256"]) == 64
        assert "seen_order_ids" not in session["state_after"]
    assert len(r["final_state"]["seen_order_ids"]) == 3
