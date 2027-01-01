from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from reproduce_registry_gap import sample, shift

from evoquant.report import digest, encoded
from evoquant.research_dispatch import CYCLE, dispatch
from evoquant.shadow_independence import TABLE, economic_identity
from evoquant.shadow_registry import register, review

ROOT = Path(__file__).resolve().parent


def counts(path):
    with closing(sqlite3.connect(path)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("arena_events", TABLE, "shadow_events")
            if name in tables
        }


def no_execution(r):
    assert not r["execution_enabled"] and not r["automatic_deployment"]
    if "independence_verified" in r:
        assert not r["independence_verified"]


def test_exact_decimal_scaling_and_shift_identity():
    a = sample()
    b = shift(a, mult=Decimal("0.5"))
    assert economic_identity(a) == economic_identity(b)
    c = copy.deepcopy(a)
    for row in c["bars"]:
        row["close"] = str(Decimal(str(row["close"])).quantize(Decimal("0.000000")))
    assert economic_identity(c) == economic_identity(a)
    d = copy.deepcopy(a)
    d["bars"][-1]["close"] = "99.000000000000000000000001"
    assert economic_identity(d) != economic_identity(a)  # no float rounding in identity


def test_shifted_scaled_duplicate_rejects_and_review_excludes(tmp_path):
    path = tmp_path / "arena.sqlite"
    first = register(sample(), path, strict_evidence=True)
    second = register(shift(sample()), path, strict_evidence=True)
    assert first["schema"] == "evoquant.registered-arena-strict/1"
    assert first["decision"] == "review_only" and first["evidence_audit"]["flags"] == []
    audit = second["evidence_audit"]
    assert second["registration"]["flags"] == []  # old time-only check saw no conflict
    assert second["registration"]["original_decision"] == "review_only"
    assert second["decision"] == "retain_baseline"
    assert audit["flags"] == ["economic_holdout_reused", "economic_path_reused"]
    assert audit["duplicate_count"] == 1 and len(audit["witnesses"]) == 1
    assert audit["witnesses"][0]["arena_receipt"] == first["registration"]["receipt"]
    assert first["evidence_audit"]["identity"] == audit["identity"]
    assert not audit["training_allowed"] and not audit["external_independence_verified"]
    before = path.read_bytes()
    r = review(shift(sample()), path, strict_evidence=True)
    assert r["schema"] == "evoquant.shadow-review-strict/1"
    assert r["matched"] == 2 and r["included"] == 1 and r["strict_evidence_excluded"] == 1
    assert r["experts"]["direction"]["selected"] == 1
    assert review(shift(sample()), path)["included"] == 2  # old explicit legacy route unchanged
    assert register(sample(), path, strict_evidence=True) == first
    assert register(shift(sample()), path, strict_evidence=True) == second
    assert path.read_bytes() == before
    assert counts(path) == {"arena_events": 2, TABLE: 2}
    no_execution(first)
    no_execution(second)
    no_execution(r)


def test_changed_training_same_holdout_rejected(tmp_path):
    path = tmp_path / "arena"
    a = register(sample(), path, strict_evidence=True)
    d = shift(sample())
    d["bars"][0]["close"] = str(Decimal(d["bars"][0]["close"]) + Decimal(1))
    b = register(d, path, strict_evidence=True)
    assert b["evidence_audit"]["identity"]["full"] != a["evidence_audit"]["identity"]["full"]
    assert b["evidence_audit"]["identity"]["holdout"] == a["evidence_audit"]["identity"]["holdout"]
    assert b["evidence_audit"]["flags"] == ["economic_holdout_reused"]


def test_repeated_training_new_distinct_holdout_not_blanket_rejected(tmp_path):
    path = tmp_path / "arena"
    first = register(sample(), path, strict_evidence=True)
    d = shift(sample())
    d["bars"][-1]["close"] = "981"
    second = register(d, path, strict_evidence=True)
    assert first["evidence_audit"]["identity"]["training"] == second["evidence_audit"]["identity"]["training"]
    assert first["evidence_audit"]["identity"]["holdout"] != second["evidence_audit"]["identity"]["holdout"]
    assert second["evidence_audit"]["flags"] == []
    assert review(d, path, strict_evidence=True)["included"] == 2
    assert not second["independence_verified"]


def test_exact_full_path_reused_even_with_different_split(tmp_path):
    path = tmp_path / "arena"
    register(sample(), path, strict_evidence=True)
    d = shift(sample())
    d["train_size"] += 1
    b = register(d, path, strict_evidence=True)
    assert "economic_path_reused" in b["evidence_audit"]["flags"]


def test_global_alias_and_source_relabel_cannot_escape_identity(tmp_path):
    path = tmp_path / "arena"
    first = register(sample(), path, strict_evidence=True)
    d = shift(sample(), source="other-source")
    d["cognition"]["request"]["instrument"] = "DEMO-ALIAS"
    other = register(d, path, strict_evidence=True)
    assert other["registration"]["scope"] != first["registration"]["scope"]
    assert other["registration"]["seq"] == 1 and other["evidence_audit"]["seq"] == 2
    assert "economic_path_reused" in other["evidence_audit"]["flags"]


def test_cross_segment_prior_holdout_in_training(tmp_path):
    path = tmp_path / "arena"
    original = sample()
    first = register(original, path, strict_evidence=True)
    # Use the old holdout return path as an independent-looking new training series.
    prices = [row["close"] for row in original["bars"][original["train_size"] - 1 :]]
    d = shift(original)
    split = len(prices)
    extra = [prices[-1] + i % 3 + 1 for i in range(10)]
    vals = prices + extra
    cutoff = datetime.fromisoformat(d["cognition"]["request"]["as_of"])
    d["train_size"] = split
    d["bars"] = [
        {
            "at": (cutoff - timedelta(days=len(vals) - 1 - i)).isoformat(),
            "available_at": (cutoff - timedelta(days=len(vals) - 1 - i)).isoformat(),
            "close": x,
        }
        for i, x in enumerate(vals)
    ]
    b = register(d, path, strict_evidence=True)
    assert b["evidence_audit"]["identity"]["training"] == first["evidence_audit"]["identity"]["holdout"]
    assert "economic_prior_holdout_in_training" in b["evidence_audit"]["flags"]


def test_legacy_history_unverified_backfill_no_silent_promotion(tmp_path):
    path = tmp_path / "arena"
    legacy = register(sample(), path)
    before = path.read_bytes()
    r = review(sample(), path, strict_evidence=True)
    assert r["included"] == 0 and r["strict_evidence_excluded"] == 1
    assert r["strict_evidence_reasons"] == {"legacy_economic_event_unverified": 1}
    assert path.read_bytes() == before and TABLE not in counts(path)
    d = shift(sample())
    d["bars"][-1]["close"] = "981"
    blocked = register(d, path, strict_evidence=True)
    assert blocked["evidence_audit"]["legacy_unverified_count"] == 1
    assert blocked["evidence_audit"]["flags"] == ["legacy_economic_history_unverified"]
    backfill = register(sample(), path, strict_evidence=True)
    assert backfill["registration"] == legacy["registration"]
    assert backfill["evidence_audit"]["legacy_unverified_count"] == 0
    assert backfill["evidence_audit"]["flags"] == []
    assert register(d, path, strict_evidence=True) == blocked
    review_after = review(d, path, strict_evidence=True)
    assert review_after["included"] == 1 and review_after["strict_evidence_excluded"] == 1


def test_strict_cycle_skips_lab_on_duplicate(tmp_path):
    first = dispatch(CYCLE, sample(), workspace=tmp_path, strict_evidence=True)
    second = dispatch(CYCLE, shift(sample()), workspace=tmp_path, strict_evidence=True)
    assert first["schema"] == "evoquant.shadow-cycle-strict/1" and first["lab"] is not None
    assert first["strict_evidence_blocked"] is False
    assert second["strict_evidence_blocked"] is True and second["decision"] == "retain_baseline"
    assert second["stages"]["lab"] == "strict_evidence" and second["lab"] is None
    assert second["ensemble"] is None and second["diagnostics"] is None
    assert second["history"]["included"] == 1
    assert "economic_path_reused" in second["reasons"]
    no_execution(first)
    no_execution(second)


def test_existing_overlap_and_risk_veto_not_relaxed(tmp_path):
    a = sample()
    register(a, tmp_path / "a", strict_evidence=True)
    b = sample()
    b["source"] = "other"
    b["bars"][-1]["close"] = 98
    overlap = register(b, tmp_path / "a", strict_evidence=True)
    assert overlap["registration"]["flags"] and overlap["decision"] == "retain_baseline"
    c = shift(a, days=500)
    c["cognition"]["risk"]["risk_budget_ok"] = False
    r = register(c, tmp_path / "b", strict_evidence=True)
    assert "risk_budget_rejected" in r["reasons"] and r["decision"] == "retain_baseline"
    no_execution(r)


def test_atomic_sidecar_failure_rolls_back_arena_and_retry(tmp_path):
    path = tmp_path / "arena"
    register(sample(), path, strict_evidence=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            f"CREATE TRIGGER block BEFORE INSERT ON {TABLE} BEGIN SELECT RAISE(ABORT,'strict sidecar failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="strict sidecar failure"):
        register(shift(sample()), path, strict_evidence=True)
    assert counts(path) == {"arena_events": 1, TABLE: 1}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER block")
    done = register(shift(sample()), path, strict_evidence=True)
    assert done["registration"]["seq"] == done["evidence_audit"]["seq"] == 2
    assert counts(path) == {"arena_events": 2, TABLE: 2}


def test_strict_cycle_rollback_includes_both_ledgers_and_sidecar(tmp_path, monkeypatch):
    from evoquant import shadow_lab

    def fail(*_a, **_k):
        raise ValueError("post-sidecar lab failure")

    monkeypatch.setattr(shadow_lab, "_explore", fail)
    with pytest.raises(ValueError, match="post-sidecar"):
        dispatch(CYCLE, sample(), workspace=tmp_path, strict_evidence=True)
    folder = tmp_path / "studio2-managed"
    assert counts(folder / "shadow-arena.sqlite") == {}
    assert counts(folder / "shadow-monitor.sqlite") == {}


def test_concurrent_idempotence(tmp_path):
    path = tmp_path / "arena"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: register(sample(), path, strict_evidence=True), range(8)))
    assert len({r["receipt_id"] for r in results}) == 1
    assert counts(path) == {"arena_events": 1, TABLE: 1}


def test_strict_integrity_reject_corrupted_sidecar_and_link(tmp_path):
    path = tmp_path / "sidecar"
    register(sample(), path, strict_evidence=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"UPDATE {TABLE} SET payload='{{}}'")
    with pytest.raises(ValueError, match="checksum"):
        review(sample(), path, strict_evidence=True)
    path2 = tmp_path / "linked"
    register(sample(), path2, strict_evidence=True)
    with closing(sqlite3.connect(path2)) as db, db:
        p = db.execute("SELECT payload FROM arena_events").fetchone()[0]
        raw = json.loads(p)
        raw["original_reasons"] = ["tampered"]
        edited = encoded(raw)
        db.execute("UPDATE arena_events SET payload=?,checksum=?", (edited.decode(), digest(edited)))
    with pytest.raises(ValueError, match="chain|checksum"):
        review(sample(), path2, strict_evidence=True)


def test_rehashed_inconsistent_witness_rejected(tmp_path):
    path = tmp_path / "arena"
    register(sample(), path, strict_evidence=True)
    register(shift(sample()), path, strict_evidence=True)
    with closing(sqlite3.connect(path)) as db, db:
        raw = json.loads(db.execute(f"SELECT payload FROM {TABLE} WHERE seq=2").fetchone()[0])
        raw["witnesses"][0]["reasons"] = ["economic_prior_training_in_holdout"]
        p = encoded(raw)
        db.execute(f"UPDATE {TABLE} SET payload=?,checksum=? WHERE seq=2", (p.decode(), digest(p)))
    with pytest.raises(ValueError, match="witness"):
        review(shift(sample()), path, strict_evidence=True)


def test_witness_and_registry_bounds(tmp_path, monkeypatch):
    from evoquant import shadow_independence as si

    path = tmp_path / "arena"
    register(sample(), path, strict_evidence=True)
    monkeypatch.setattr(si, "MAX_EVENTS", 1)
    with pytest.raises(ValueError, match="exceeds bound"):
        register(shift(sample()), path, strict_evidence=True)
    assert counts(path) == {"arena_events": 1, TABLE: 1}
    monkeypatch.setattr(si, "MAX_EVENTS", 10000)
    monkeypatch.setattr(si, "MAX_WITNESSES", 2)
    for i in range(1, 5):
        result = register(shift(sample(), days=400 * i, source=f"relabel-{i}"), path, strict_evidence=True)
    assert result["evidence_audit"]["duplicate_count"] == 4
    assert len(result["evidence_audit"]["witnesses"]) == 2
    assert review(shift(sample(), days=1600), path, strict_evidence=True)["included"] == 1


def test_decimal_precision_bound_fails_closed(tmp_path):
    d = sample()
    d["bars"][-1]["close"] = "99." + ("1" * 90)
    path = tmp_path / "arena"
    with pytest.raises(ValueError, match="precision"):
        register(d, path, strict_evidence=True)
    assert counts(path) == {}


def test_strict_cli_replay_restart_and_default_parity(tmp_path, monkeypatch):
    # Windows consoles need not have a Unicode code page. Exercise the inherited
    # legacy environment deliberately; the subprocess transport is explicitly UTF-8.
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    a = tmp_path / "first.json"
    b = tmp_path / "duplicate.json"
    a.write_text(json.dumps(sample()))
    b.write_text(json.dumps(shift(sample())))

    def run(src, action, path, db, strict=False, rc=0):
        env = {**os.environ, "PYTHONPATH": str(src), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        cmd = [sys.executable, "-m", "evoquant", action, "--input", str(path), "--db", str(db)]
        if strict:
            cmd.append("--strict-evidence")
        p = subprocess.run(
            cmd, cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False
        )
        assert p.returncode == rc, (p.stdout, p.stderr)
        return p.stdout

    legacydb = tmp_path / "legacy-db"
    candidatedb = tmp_path / "candidate-default-db"
    for path in (a, b):
        assert run(Path(os.environ["EVO_PHASE8_BASELINE"]) / "src", "financial-shadow-register", path, legacydb) == run(
            ROOT.parents[1] / "src", "financial-shadow-register", path, candidatedb
        )
    assert run(Path(os.environ["EVO_PHASE8_BASELINE"]) / "src", "financial-shadow-review", b, legacydb) == run(
        ROOT.parents[1] / "src", "financial-shadow-review", b, candidatedb
    )
    strictdb = tmp_path / "strict-db"
    first = run(ROOT.parents[1] / "src", "financial-shadow-register", a, strictdb, True)
    second = run(ROOT.parents[1] / "src", "financial-shadow-register", b, strictdb, True)
    before = hashlib.sha256(strictdb.read_bytes()).hexdigest()
    assert run(ROOT.parents[1] / "src", "financial-shadow-register", a, strictdb, True) == first
    assert run(ROOT.parents[1] / "src", "financial-shadow-register", b, strictdb, True) == second
    r = json.loads(run(ROOT.parents[1] / "src", "financial-shadow-review", b, strictdb, True))
    assert r["included"] == 1 and r["strict_evidence_excluded"] == 1
    assert hashlib.sha256(strictdb.read_bytes()).hexdigest() == before


def test_unsupported_strict_evidence_route_refused(tmp_path):
    with pytest.raises(ValueError, match="strict evidence mode"):
        dispatch("financial-shadow-arena", sample(), strict_evidence=True)


def test_rehashed_removed_duplicate_flags_and_witnesses_still_rejected(tmp_path):
    path = tmp_path / "arena"
    register(sample(), path, strict_evidence=True)
    register(shift(sample()), path, strict_evidence=True)
    # Hashes are not signatures; recompute local semantic consistency even
    # when someone removes the recorded duplicate veto and rehashes its row.
    with closing(sqlite3.connect(path)) as db, db:
        raw = json.loads(db.execute(f"SELECT payload FROM {TABLE} WHERE seq=2").fetchone()[0])
        raw.update(flags=[], duplicate_count=0, witnesses=[])
        p = encoded(raw)
        db.execute(f"UPDATE {TABLE} SET payload=?,checksum=? WHERE seq=2", (p.decode(), digest(p)))
    with pytest.raises(ValueError, match="duplicate witness/history"):
        review(shift(sample()), path, strict_evidence=True)
