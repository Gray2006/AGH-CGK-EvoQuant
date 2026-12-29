"""Optional CGK evidence import for predeclared factor-family training.

The host first replays the full report. CGK receives only a training scope,
candidate identities, and boolean training gates; no prices, holdout metrics
or executable strategy code. Learning cannot change selection or deploy.
"""

import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from .daily_quality import daily_quality
from .factor_family import FAMILY_SCHEMA
from .strategy_research import verify_expression

GOAL = "factor-training-screen"
STRATEGY = "factor-training-gate-v1"
MAX_BUDGET = 128


def training_failures(trials):
    """One primary reason per rejected candidate, using both training cost scenarios."""
    counts = {"no_fills": 0, "risk_stop": 0, "base_loss": 0, "stress_loss": 0}
    for trial in trials:
        if trial["eligible"]:
            continue
        pair = trial["base"], trial["double_cost"]
        if any(m["risk_stopped"] for m in pair):
            reason = "risk_stop"
        elif any(not m["fills"] for m in pair):
            reason = "no_fills"
        elif Decimal(pair[0]["net_return"]) < 0:
            reason = "base_loss"
        else:
            reason = "stress_loss"
        counts[reason] += 1
    return counts


def learn_family_training(snapshot, report, db_path: Path, *, market=None, budget: int = 32) -> dict:
    if type(budget) is not int or not 0 <= budget <= MAX_BUDGET:
        raise ValueError("family learning budget must be 0..128")
    if report.get("schema") != FAMILY_SCHEMA or not verify_expression(snapshot, report, market):
        raise ValueError("factor family report must reproduce before learning")
    try:
        from agh_cgk import __version__ as cgk_version
        from agh_cgk.experiments import Design
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; install .[cgk] for family learning") from exc
    if cgk_version != "1.2.0":
        raise ValueError("family learning requires tested CGK 1.2.0")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("family learning journal must be a regular local SQLite file")
    if budget == 0 and not db_path.is_file():
        raise ValueError("a zero-budget audit needs an existing journal")
    ledger = None
    blocked = 0
    remaining = budget
    records = []
    for fold in report["folds"]:
        scope = fold["training_scope_sha256"]
        evidence = fold["training_evidence_sha256"]
        quality = daily_quality(snapshot.bars[: fold["train_end"]], market.profile.market if market else None)
        if quality["issues"]:
            blocked += 1
            records.append(
                {
                    "training_scope_sha256": scope,
                    "training_evidence_sha256": evidence,
                    "quality": quality,
                    "training_failures": None,
                    "new_training_receipts": 0,
                    "complete": False,
                }
            )
            continue
        if ledger is None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            ledger = TaskLedger(db_path)
        project = "evoquant:factor:" + scope
        fact = Fact("factor_training", "evidence_sha256", evidence, "replayed-local-training", 0)
        existing = ledger.recall(project, fact.subject, fact.relation, as_of=0)
        if existing is not None and existing != fact:
            raise ValueError("CGK fact conflicts with frozen factor training")
        gates = {t["candidate"]: t["eligible"] for t in fold["training_trials"]}
        design = Design((("candidate", tuple(sorted(gates))),))
        expected = {
            design.sample(scope, case): (STRATEGY, None if gates[case["candidate"]] else "experiment_failure")
            for case in design.cases()
        }

        def audited(project=project, expected=expected):
            with closing(sqlite3.connect(db_path)) as db:
                rows = db.execute(
                    "SELECT sample,strategy,problem FROM attempts WHERE project=? AND goal=?", (project, GOAL)
                ).fetchall()
            actual = {sample: (strategy, problem) for sample, strategy, problem in rows}
            if len(actual) != len(rows) or any(expected.get(sample) != outcome for sample, outcome in actual.items()):
                raise ValueError("stored CGK factor receipts differ from replay")
            return len(actual)

        before = audited()
        if existing is None and before:
            raise ValueError("stored factor votes lack training identity")
        if remaining and before < len(expected):
            if existing is None:
                ledger.remember(project, fact)
            # The callable closes over boolean training gates only. No holdout access.
            ledger.experiment(
                project,
                GOAL,
                STRATEGY,
                scope,
                design,
                lambda case, gates=gates: gates[case["candidate"]],
                budget=min(remaining, len(expected) - before),
            )
        after = audited()
        new = after - before
        if new < 0 or new > remaining:
            raise ValueError("concurrent changes to factor learning journal; retry audit")
        remaining -= new
        records.append(
            {
                "training_scope_sha256": scope,
                "training_evidence_sha256": evidence,
                "quality": quality,
                "training_failures": training_failures(fold["training_trials"]),
                "new_training_receipts": new,
                "recorded_training_receipts": after,
                "expected_training_receipts": len(expected),
                "complete": after == len(expected),
            }
        )
    return {
        "schema": "evoquant.factor-learning/1",
        "cgk_version": cgk_version,
        "new_training_receipts": budget - remaining,
        "remaining_budget": remaining,
        "records": records,
        "quality_blocked_folds": blocked,
        "complete": all(r["complete"] for r in records),
        "heldout_results_ingested": False,
        "selection_modified": False,
        "model_calls": 0,
        "model_tokens": 0,
        "automatic_deployment": False,
    }
