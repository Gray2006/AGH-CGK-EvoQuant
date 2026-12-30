"""Opt-in, model-free CGK bounded experiments with a frozen chronological split.

The host owns the financial simulator, evaluation criteria and candidate selection.
CGK persists Boolean results, controls the experiment budget and computes contrasts.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .cgk_compat import bind_frozen_version, require_supported
from .data import FIELDS, Snapshot, parse
from .engine import Config, Strategy, run
from .report import digest, encoded

LOOKBACKS = (20, 5, 10, 40)
DEFAULT_CONFIG = Config()


def subset(snapshot: Snapshot, start: int, stop: int) -> Snapshot:
    rows = [",".join(FIELDS)]
    for b in snapshot.bars[start:stop]:
        rows.append(f"{b.day},{b.open},{b.close},{b.volume},{int(b.tradable)}")
    return parse(("\n".join(rows) + "\n").encode())


def _select(trials: dict[int, dict]) -> int | None:
    eligible = [k for k, v in trials.items() if v["passed"]]
    return min(
        eligible,
        key=lambda k: (
            -Decimal(trials[k]["metrics"]["net_return"]),
            Decimal(trials[k]["metrics"]["max_drawdown"]),
            k,
        ),
        default=None,
    )


def _screen_metrics(training: Snapshot, config: Config, lookback: int) -> dict:
    metrics = run(training, config, Strategy("trend", lookback))["metrics"]
    passed = not metrics["risk_stopped"] and Decimal(metrics["net_return"]) >= 0
    return {"metrics": metrics, "passed": passed}


def _holdout_metrics(snapshot: Snapshot, config: Config, selected: int | None) -> dict:
    results = {name: run(snapshot, config, Strategy(name, 20))["metrics"] for name in ("cash", "hold", "trend")}
    if selected is not None:
        results["candidate"] = run(snapshot, config, Strategy("trend", selected))["metrics"]
    return {
        "selected_lookback": selected,
        "metrics": results,
        "status": "evaluated_not_approved",
        "warning": "Single holdout; no statistical or real-market profitability claim.",
    }


def audit_screening(snapshot: Snapshot, db_path: Path, config: Config, screened: dict) -> int:
    """Explicit deterministic full upstream replay. Never vote or overwrite stored results."""
    from agh_cgk.experiments import Design

    split = screened["identity"]["split"]
    train, holdout = subset(snapshot, 0, split), subset(snapshot, split, len(snapshot.bars))
    if (train.sha256, holdout.sha256) != (screened["identity"]["train_sha256"], screened["identity"]["holdout_sha256"]):
        raise ValueError("screening snapshot identity mismatch")
    trials = {k: _screen_metrics(train, config, k) for k in LOOKBACKS}
    if {str(k): v for k, v in trials.items()} != screened["trials"]:
        raise ValueError("recomputed screening training metrics differ")
    # Verify the original pinned CGK receipt inputs and outcomes as well.
    design = Design((("lookback", LOOKBACKS),))
    expected = {
        design.sample(train.sha256, {"lookback": k}): ("trend-screen-v1", None if v["passed"] else "experiment_failure")
        for k, v in trials.items()
    }
    with closing(sqlite3.connect(db_path)) as db:
        rows = db.execute(
            "SELECT sample,strategy,problem FROM attempts WHERE project=? AND goal=?",
            (screened["project"], "trend-parameter-screen"),
        ).fetchall()
    if {sample: (strategy, problem) for sample, strategy, problem in rows} != expected:
        raise ValueError("screening CGK receipts differ from replay")
    selected = _select(trials)
    final = _holdout_metrics(holdout, config, selected)
    if final != screened["holdout"]:
        raise ValueError("recomputed screening holdout or selection differs")
    return len(trials) + len(final["metrics"])


def research(snapshot: Snapshot, db_path: Path, *, config: Config = DEFAULT_CONFIG, budget: int = 4) -> dict:
    try:
        from agh_cgk import __version__ as cgk_version
        from agh_cgk.experiments import Design
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; install .[cgk] for research") from exc
    require_supported(cgk_version)
    if type(budget) is not int or not 0 <= budget <= len(LOOKBACKS):
        raise ValueError("budget must be 0..4")
    if len(snapshot.bars) < 120:
        raise ValueError("research requires at least 120 chronological sessions")
    config.values()
    split = len(snapshot.bars) * 3 // 5
    train, holdout = subset(snapshot, 0, split), subset(snapshot, split, len(snapshot.bars))
    identity = {
        "schema": "evoquant.research/1",
        "engine_version": ENGINE_CONTRACT_VERSION,
        "cgk_version": cgk_version,
        "input_sha256": snapshot.sha256,
        "train_sha256": train.sha256,
        "holdout_sha256": holdout.sha256,
        "split": split,
        "lookbacks": list(LOOKBACKS),
        "config": asdict(config),
        "objective": "training risk_not_stopped and nonnegative net_return; rank net_return descending then drawdown ascending",
    }
    # One database per frozen experiment. No external data or model calls.
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("research database must be a regular local file")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    metadata = encoded(identity).decode()
    with closing(sqlite3.connect(db_path)) as db, db:
        # Keep host tables distinct from CGK's own attempt/fact tables.
        db.execute("CREATE TABLE IF NOT EXISTS eq_manifest (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS eq_trials (lookback INTEGER PRIMARY KEY, summary TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS eq_final (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT)")
        row = db.execute("SELECT body FROM eq_manifest WHERE id=1").fetchone()
        if row is None:
            db.execute("INSERT INTO eq_manifest VALUES(1,?)", (metadata,))
        elif row[0] != metadata:
            identity = bind_frozen_version(
                identity,
                row[0],
                error="research database bound to another immutable experiment; use a different local file",
            )
        before = {int(k): json.loads(v) for k, v in db.execute("SELECT lookback,summary FROM eq_trials")}
        final = db.execute("SELECT body FROM eq_final WHERE id=1").fetchone()
    project = "evoquant:" + digest(encoded(identity))
    ledger = TaskLedger(db_path)
    fact = Fact("research", "training_data_sha256", train.sha256, "local-snapshot", 0)
    existing = ledger.recall(project, fact.subject, fact.relation, as_of=0)
    if existing is None:
        ledger.remember(project, fact)
    elif existing != fact:
        raise ValueError("CGK fact mismatch")

    executed = 0
    holdout_runs = 0

    def evaluate(case):
        nonlocal executed
        lookback = case["lookback"]
        with closing(sqlite3.connect(db_path)) as db, db:
            row = db.execute("SELECT summary FROM eq_trials WHERE lookback=?", (lookback,)).fetchone()
            if row is not None:
                return json.loads(row[0])["passed"]
            summary = _screen_metrics(train, config, lookback)
            db.execute("INSERT INTO eq_trials VALUES(?,?)", (lookback, encoded(summary).decode()))
            executed += 1
            return summary["passed"]

    design = Design((("lookback", LOOKBACKS),))
    effects = ledger.experiment(
        project, "trend-parameter-screen", "trend-screen-v1", train.sha256, design, evaluate, budget=budget
    )
    with closing(sqlite3.connect(db_path)) as db, db:
        trials = {int(k): json.loads(v) for k, v in db.execute("SELECT lookback,summary FROM eq_trials")}
        if not set(before).issubset(trials) or not set(trials).issubset(LOOKBACKS):
            raise ValueError("inconsistent experiment journal")
        complete = set(trials) == set(LOOKBACKS) and all(e.missing == 0 for e in effects)
        if complete and final is None:
            selected = _select(trials)
            # Never examine the holdout while selecting a candidate. Final is written once.
            holdout_result = _holdout_metrics(holdout, config, selected)
            holdout_runs = len(holdout_result["metrics"])
            db.execute("INSERT INTO eq_final VALUES(1,?)", (encoded(holdout_result).decode(),))
        elif final is not None:
            if not complete:
                raise ValueError("frozen final exists without complete discovery evidence")
            holdout_result = json.loads(final[0])
            selected = _select(trials)
            if holdout_result["selected_lookback"] != selected:
                raise ValueError("stored candidate conflicts with frozen training ranking")
            expected_keys = {"cash", "hold", "trend"} | ({"candidate"} if selected is not None else set())
            if set(holdout_result["metrics"]) != expected_keys:
                raise ValueError("stored holdout conflicts with selected candidate")
        else:
            holdout_result = None
    return {
        "identity": identity,
        "runtime_cgk_version": cgk_version,
        "project": project,
        "status": "screened" if holdout_result is not None else "partial",
        "new_training_backtests": executed,
        "new_holdout_backtests": holdout_runs,
        "trial_count": len(trials),
        "model_calls": 0,
        "model_tokens": 0,
        "trials": {str(k): v for k, v in sorted(trials.items())},
        "contrasts": [{**asdict(e), "direction": e.direction} for e in effects],
        "holdout": holdout_result,
    }
