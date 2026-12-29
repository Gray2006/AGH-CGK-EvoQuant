"""Optional CGK memory of independently replayed training gates, not orders."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .derivatives import verify_file
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object

GOAL = "linear-swap-training-screen"
STRATEGY = "linear-swap-training-gate-v1"


def learn(manifest: Path, report_file: Path, db_path: Path, budget: int):
    if type(budget) is not int or not 0 <= budget <= 6:
        raise ValueError("training receipt budget must be 0..6")
    verify_file(manifest, report_file)
    report = read_object(report_file, REPORT_LIMIT)
    try:
        from agh_cgk import __version__ as version
        from agh_cgk.experiments import Design
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; use .[cgk]") from exc
    if version != "1.2.0":
        raise ValueError("requires tested CGK 1.2.0")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()) or (not budget and not db_path.is_file()):
        raise ValueError("invalid local learning journal")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    scope = report["training_scope_sha256"]
    evidence = report["training_evidence_sha256"]
    gates = {digest(encoded(trial["candidate"])): trial["eligible"] for trial in report["training"]}
    project = "evoquant:linear-swap:" + scope
    design = Design((("candidate", tuple(sorted(gates))),))
    expected = {
        design.sample(scope, case): (STRATEGY, None if gates[case["candidate"]] else "experiment_failure")
        for case in design.cases()
    }
    ledger = TaskLedger(db_path)
    fact = Fact("swap_training", "evidence_sha256", evidence, "replayed-local-training", 0)
    current = ledger.recall(project, fact.subject, fact.relation, as_of=0)
    if current is not None and current != fact:
        raise ValueError("conflicting training evidence")

    def count():
        with closing(sqlite3.connect(db_path)) as db:
            rows = db.execute(
                "SELECT sample,strategy,problem FROM attempts WHERE project=? AND goal=?", (project, GOAL)
            ).fetchall()
        actual = {s: (strategy, problem) for s, strategy, problem in rows}
        if len(actual) != len(rows) or any(expected.get(s) != outcome for s, outcome in actual.items()):
            raise ValueError("CGK training receipt differs from replay")
        return len(actual)

    before = count()
    if current is None and before:
        raise ValueError("receipts lack training identity")
    if budget and before < len(expected):
        if current is None:
            ledger.remember(project, fact)
        ledger.experiment(
            project,
            GOAL,
            STRATEGY,
            scope,
            design,
            lambda case: gates[case["candidate"]],
            budget=min(budget, len(expected) - before),
        )
    after = count()
    if not 0 <= after - before <= budget:
        raise ValueError("concurrent changes to training receipts")
    return {
        "schema": "evoquant.linear-swap-learning/1",
        "training_scope_sha256": scope,
        "training_evidence_sha256": evidence,
        "cgk_version": version,
        "new_receipts": after - before,
        "total_receipts": after,
        "expected": len(expected),
        "complete": after == len(expected),
        "holdout_ingested": False,
        "selection_modified": False,
        "model_tokens": 0,
    }
