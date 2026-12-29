from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from evoquant import factor_gate_diagnostics as diag
from evoquant.data import synthetic
from evoquant.engine import Config
from evoquant.factor_family import CATALOG_SCHEMA, default_catalog
from evoquant.report import encoded
from evoquant.strategy_research import GRID_SCHEMA, expression_study

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def all_labels():
    # Deterministic built-in synthetic data only. Three never-active and three
    # always-active hypotheses; costly risk stop makes all three true failure
    # categories observable from actual engine metrics, not invented flags.
    catalog = {
        "schema": CATALOG_SCHEMA,
        "families": [
            {
                "name": name,
                "grid": {
                    "schema": GRID_SCHEMA,
                    "expression": "close > p_threshold",
                    "parameters": {"p_threshold": thresholds},
                },
            }
            for name, thresholds in (("inactive", [200, 250, 300]), ("active", [1, 2, 3]))
        ],
    }
    snap = synthetic()
    report = expression_study(
        snap,
        catalog,
        Config(max_drawdown="0.01", fee_bps="100", slippage_bps="100"),
        source="synthetic",
        robust=True,
        family=True,
    )
    return snap, report


def runtime():
    pytest.importorskip("agh_cgk")
    from agh_cgk.tasks import TaskLedger

    return TaskLedger


def read_rows(db, sql):
    with sqlite3.connect(db) as conn:
        return conn.execute(sql).fetchall()


def test_preflight_rejects_non_synthetic_forged_snapshot_or_holdout_tamper(tmp_path, all_labels):
    s, r = all_labels
    path = tmp_path / "not-created.sqlite"
    corrupt = deepcopy(r)
    corrupt["source"] = "user_csv"
    with pytest.raises(ValueError, match="synthetic"):
        diag.diagnose_family_training(s, corrupt, path)
    forged = replace(s, bars=(replace(s.bars[0], close=s.bars[0].close + 1), *s.bars[1:]))
    assert forged.raw == s.raw and forged.sha256 == s.sha256
    with pytest.raises(ValueError, match="exact built-in"):
        diag.diagnose_family_training(forged, r, path)
    with pytest.raises(ValueError, match="without market"):
        diag.diagnose_family_training(s, r, path, market=object())
    corrupt = deepcopy(r)
    corrupt["folds"][-1]["holdout"]["base"]["candidate"]["net_return"] = "0.91"
    with pytest.raises(ValueError, match="must reproduce"):
        diag.diagnose_family_training(s, corrupt, path)
    corrupt = deepcopy(r)
    corrupt["folds"][0]["training_trials"][0]["eligible"] = not corrupt["folds"][0]["training_trials"][0]["eligible"]
    with pytest.raises(ValueError, match="must reproduce"):
        diag.diagnose_family_training(s, corrupt, path)
    assert not path.exists()


def test_component_cases_exactly_equal_gate_parts_and_identity(all_labels):
    s, report = all_labels
    scopes = diag._scopes(s, report, None)
    all_samples = set()
    for scope, fold in zip(scopes, report["folds"], strict=True):
        assert len(scope.cases) == 6 * len(fold["training_trials"])
        trials = {t["candidate"]: t for t in fold["training_trials"]}
        for case in scope.cases:
            assert case.sample not in all_samples
            all_samples.add(case.sample)
            metrics = trials[case.candidate][case.scenario]
            checks = {
                "nonzero_fills": metrics["fills"] > 0,
                "not_risk_stopped": not metrics["risk_stopped"],
                "nonnegative_net_return": Decimal(metrics["net_return"]) >= 0,
            }
            assert case.passed is checks[case.component]
            assert case.problem == (None if case.passed else diag.PROBLEMS[case.component])
        assert scope.manifest == diag._scopes(s, report, None)[0 if scope is scopes[0] else 1].manifest


def test_actual_cgk_fixed_reasons_budget_restart_and_no_holdout_content(tmp_path, all_labels, monkeypatch):
    TaskLedger = runtime()
    s, r = all_labels
    path = tmp_path / "gates.sqlite"

    def never(*args, **kwargs):
        raise AssertionError("diagnostic must use typed fixed record, not experiment or model")

    monkeypatch.setattr(TaskLedger, "experiment", never)
    first = diag.diagnose_family_training(s, r, path, budget=3)
    assert first["new_gate_receipts"] == 3 and not first["complete"]
    second = diag.diagnose_family_training(s, r, path, budget=128)
    assert second["new_gate_receipts"] == 69 and second["complete"]
    assert second["known_training_failure_counts"] == {"no_fills": 12, "risk_stopped": 12, "negative_net_return": 12}
    assert second["recorded_training_failure_counts"] == second["known_training_failure_counts"]
    assert not second["heldout_results_ingested"] and not second["selection_modified"]
    assert not second["generalization_verified"] and not second["automatic_deployment"]
    assert second["model_calls"] == second["model_tokens"] == 0
    before = path.read_bytes()
    audited = diag.diagnose_family_training(s, r, path, budget=0)
    assert audited["complete"] and audited["new_gate_receipts"] == 0
    assert path.read_bytes() == before
    restarted = diag.diagnose_family_training(s, r, path, budget=12)
    assert restarted["new_gate_receipts"] == 0
    expected = {c.attempt for scope in diag._scopes(s, r, None) for c in scope.cases}
    actual = set(read_rows(path, "SELECT project,goal,sample,strategy,problem FROM attempts"))
    assert actual == expected
    for fold in r["folds"]:
        assert fold["holdout_sha256"] not in repr(actual)
    assert all(t[1] == diag.GOAL and t[3].startswith("factor-gate-v1:") for t in actual)
    assert all(
        scope["training_evidence_sha256"] in repr(read_rows(path, "SELECT value FROM facts"))
        for scope in second["records"]
    )


def test_cli_zero_budget_reads_same_journal_without_rewriting(tmp_path, all_labels):
    runtime()
    s, r = all_labels
    report_path = tmp_path / "family.json"
    report_path.write_bytes(encoded(r))
    db = tmp_path / "journal.sqlite"
    diag.diagnose_family_training(s, r, db, budget=2)
    raw = db.read_bytes()
    out = tmp_path / "audit.json"
    cmd = [
        sys.executable,
        "-m",
        "evoquant.factor_gate_diagnostics",
        "--report",
        str(report_path),
        "--db",
        str(db),
        "--budget",
        "0",
        "--out",
        str(out),
    ]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), env.get("PYTHONPATH", "")])
    result = subprocess.run(cmd, cwd=ROOT, env=env, check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["new_gate_receipts"] == 0 and not value["complete"]
    assert out.read_bytes() == encoded(value)
    assert db.read_bytes() == raw
    assert subprocess.run(cmd, cwd=ROOT, env=env, check=False, capture_output=True).returncode != 0
    assert db.read_bytes() == raw


@pytest.mark.parametrize("kind", ["after_record", "before_record", "after_fact"])
def test_restart_reservation_recovery_and_zero_budget_no_mutation(tmp_path, all_labels, monkeypatch, kind):
    TaskLedger = runtime()
    s, r = all_labels
    db = tmp_path / "gate.sqlite"
    original_record = TaskLedger.record
    original_remember = TaskLedger.remember

    def stop_record(self, *args, **kwargs):
        if kind == "after_record":
            original_record(self, *args, **kwargs)
        raise KeyboardInterrupt

    def stop_fact(self, *args, **kwargs):
        original_remember(self, *args, **kwargs)
        raise KeyboardInterrupt

    if kind == "after_fact":
        monkeypatch.setattr(TaskLedger, "remember", stop_fact)
    else:
        monkeypatch.setattr(TaskLedger, "record", stop_record)
    with pytest.raises(KeyboardInterrupt):
        diag.diagnose_family_training(s, r, db, budget=1)
    before = db.read_bytes()
    zero = diag.diagnose_family_training(s, r, db, budget=0)
    assert db.read_bytes() == before and not zero["complete"]
    assert zero["new_gate_receipts"] == 0
    scope = zero["records"][0]
    assert scope["recorded_gate_receipts"] == int(kind == "after_record")
    assert scope["pending_gate_receipts"] == int(kind != "after_fact")
    monkeypatch.setattr(TaskLedger, "record", original_record)
    monkeypatch.setattr(TaskLedger, "remember", original_remember)
    after = diag.diagnose_family_training(s, r, db, budget=1)
    assert after["new_gate_receipts"] == 1
    assert after["records"][0]["committed_gate_receipts"] == 1 + int(kind == "after_record")
    assert after["records"][0]["pending_gate_receipts"] == 0


@pytest.mark.parametrize(
    "kind", ["problem", "attempt_deleted", "marker_deleted", "fact_deleted", "scope_conflict", "foreign"]
)
def test_conflicting_or_missing_local_records_rejected(tmp_path, all_labels, kind):
    runtime()
    s, r = all_labels
    db = tmp_path / "gate.sqlite"
    diag.diagnose_family_training(s, r, db, budget=3)
    with sqlite3.connect(db) as conn:
        if kind == "problem":
            conn.execute("UPDATE attempts SET problem='unexpected' WHERE rowid=(SELECT min(rowid) FROM attempts)")
        elif kind == "attempt_deleted":
            conn.execute("DELETE FROM attempts WHERE rowid=(SELECT min(rowid) FROM attempts)")
        elif kind == "marker_deleted":
            conn.execute("DELETE FROM gate_receipts WHERE rowid=(SELECT min(rowid) FROM gate_receipts)")
        elif kind == "fact_deleted":
            conn.execute("DELETE FROM facts")
        elif kind == "scope_conflict":
            conn.execute("UPDATE gate_scopes SET evidence=?", ("0" * 64,))
        else:
            conn.execute("INSERT INTO facts VALUES('other','subject','relation','value','source',0)")
    before = db.read_bytes()
    with pytest.raises(ValueError):
        diag.diagnose_family_training(s, r, db, budget=0)
    with pytest.raises(ValueError):
        diag.diagnose_family_training(s, r, db, budget=3)
    assert db.read_bytes() == before


def test_independent_journal_does_not_mutate_existing_cgk_ledger(tmp_path, all_labels):
    TaskLedger = runtime()
    from agh_cgk.tasks import Fact

    s, r = all_labels
    db = tmp_path / "legacy.sqlite"
    TaskLedger(db).remember("old-project", Fact("subject", "relation", "value", "source", 0))
    before = db.read_bytes()
    with pytest.raises(ValueError, match="dedicated"):
        diag.diagnose_family_training(s, r, db, budget=4)
    assert db.read_bytes() == before


def test_zero_budget_fresh_and_invalid_budget_no_writes(tmp_path, all_labels):
    runtime()
    s, r = all_labels
    db = tmp_path / "missing.sqlite"
    for budget in (True, -1, 129, 0):
        with pytest.raises(ValueError):
            diag.diagnose_family_training(s, r, db, budget=budget)
        assert not db.exists()


def test_two_writers_respect_per_call_budgets_and_no_duplicate_receipts(tmp_path, all_labels):
    runtime()
    s, r = all_labels
    db = tmp_path / "gate.sqlite"
    diag.diagnose_family_training(s, r, db, budget=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [f.result() for f in [pool.submit(diag.diagnose_family_training, s, r, db, budget=3) for _ in range(2)]]
    assert a["new_gate_receipts"] == b["new_gate_receipts"] == 3
    assert len(read_rows(db, "SELECT sample FROM attempts")) == 7
    status = diag.diagnose_family_training(s, r, db, budget=0)
    assert sum(r["committed_gate_receipts"] for r in status["records"]) == 7


def test_default_catalog_actual_gate_case_count(tmp_path):
    runtime()
    s = synthetic()
    r = expression_study(s, default_catalog(), source="synthetic", robust=True, family=True)
    path = tmp_path / "gates.sqlite"
    result = diag.diagnose_family_training(s, r, path, budget=128)
    assert result["new_gate_receipts"] == 108 and result["complete"]
    assert result["known_training_failure_counts"]["negative_net_return"] == 12
