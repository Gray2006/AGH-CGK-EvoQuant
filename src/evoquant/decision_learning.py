"""Bounded, causal target-duration experiments with opt-in CGK training receipts.

This is a research policy, never a live order or a promise of profitability.
The tenure is a target-duration limit, not a guarantee of liquidation: the
existing execution engine alone determines whether a sale can actually fill.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from decimal import Decimal as D
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot, synthetic
from .engine import Config, Strategy, run
from .market import MarketData
from .report import digest, encoded
from .research import subset
from .walkforward import stress_config

SCHEMA = "evoquant.decision-learning/1"
LOOKBACKS = (5, 20)
TENURES = (3, 10, 20)
GOAL = "trade-duration-training"
STRATEGY = "trade-duration-gates-v1"
MAX_BUDGET = 72
DEFAULT_CONFIG = Config()


@dataclass(frozen=True)
class TenureSignal:
    lookback: int
    max_target_sessions: int

    def validate(self):
        if self.lookback not in LOOKBACKS or self.max_target_sessions not in TENURES:
            raise ValueError("unsupported preregistered signal")
        object.__setattr__(self, "_last_count", 0)
        object.__setattr__(self, "_streak", 0)

    def invested(self, history):
        if len(history) != self._last_count + 1:
            raise ValueError("signal requires sequential completed daily closes")
        object.__setattr__(self, "_last_count", len(history))
        trend = len(history) >= self.lookback and history[-1] > sum(history[-self.lookback :]) / self.lookback
        if not trend or self._streak >= self.max_target_sessions:
            object.__setattr__(self, "_streak", 0)
            return False
        object.__setattr__(self, "_streak", self._streak + 1)
        return True


def _gate(metrics, benchmark):
    """Cash and fixed trend are real alternatives; failed risk gates cannot win."""
    return bool(
        metrics["fills"] > 0
        and not metrics["risk_stopped"]
        and D(metrics["net_return"]) > max(D(0), D(benchmark["trend"]["net_return"]))
        and D(metrics["max_drawdown"]) <= D(benchmark["hold"]["max_drawdown"])
    )


def _windows(n, train, test, gap):
    if any(type(x) is not int for x in (train, test, gap)) or train < 41 or test < 22 or not 1 <= gap <= 60:
        raise ValueError("train >=41, test >=22 and purge gap 1..60 sessions required")
    windows = [(start - gap, start, start + test) for start in range(train + gap, n - test + 1, test)]
    if not 2 <= len(windows) <= 12:
        raise ValueError("require 2..12 disjoint evaluation windows")
    return windows


def decision_study(
    snapshot: Snapshot,
    *,
    config: Config = DEFAULT_CONFIG,
    min_train: int = 80,
    test_size: int = 40,
    gap: int = 1,
    source: str = "user_csv",
    market: MarketData | None = None,
) -> dict:
    if source not in {"synthetic", "user_csv", "market_profile"} or (source == "market_profile") != (
        market is not None
    ):
        raise ValueError("invalid data source")
    if source == "synthetic" and snapshot != synthetic():
        raise ValueError("synthetic source must be the fixed fixture")
    if len(snapshot.bars) > 4000:
        raise ValueError("research bounded at 4000 sessions")
    config.values()
    stressed = stress_config(config)
    identity = {"input_sha256": snapshot.sha256, "source": source, "config": asdict(config)}
    if market is not None:
        if market.snapshot != snapshot or D(config.fee_bps) or D(config.fee_fixed) != D(market.profile.fixed_fee):
            raise ValueError("market study must use exact market rules and declared side-specific fees")
        identity.update(
            profile_sha256=market.profile_sha256, data_sha256=market.data_sha256, market_profile=asdict(market.profile)
        )
    windows = _windows(len(snapshot.bars), min_train, test_size, gap)
    if sum(18 * end + 8 * (stop - start) for end, start, stop in windows) > 500_000:
        raise ValueError("research work budget exceeded")

    def segment(start, stop):
        if market is None:
            return subset(snapshot, start, stop), None, None
        # Segment identity excludes all future bars (including full-input hash).
        segment_rows = [
            {"bar": asdict(b), "session": asdict(l), "times": list(t)}
            for b, l, t in zip(
                snapshot.bars[start:stop],
                market.execution.sessions[start:stop],
                market.sessions[start:stop],
                strict=True,
            )
        ]
        payload = [
            {
                "bar": {k: str(v) for k, v in r["bar"].items()},
                "session": {k: str(v) for k, v in r["session"].items()},
                "times": r["times"],
            }
            for r in segment_rows
        ]
        key = digest(encoded({"profile": market.profile_sha256, "sessions": payload}))
        ss = Snapshot(snapshot.bars[start:stop], key, b"")
        base = replace(market.execution, sessions=market.execution.sessions[start:stop])
        double = replace(base, buy_fee_bps=base.buy_fee_bps * 2, sell_fee_bps=base.sell_fee_bps * 2)
        base.validate(len(ss.bars))
        double.validate(len(ss.bars))
        return ss, base, double

    def measures(seg, factory):
        ss, base, double = seg
        return {
            "base": run(ss, config, factory(), execution=base)["metrics"],
            "double_cost": run(ss, stressed, factory(), execution=double)["metrics"],
        }

    def controls(seg):
        rows = {name: measures(seg, lambda name=name: Strategy(name, 20)) for name in ("cash", "hold", "trend")}
        return {cost: {name: r[cost] for name, r in rows.items()} for cost in ("base", "double_cost")}

    specs = [{"lookback": lookback, "max_target_sessions": tenure} for lookback in LOOKBACKS for tenure in TENURES]
    folds = []
    for train_end, test_start, test_end in windows:
        train = segment(0, train_end)
        benchmark = controls(train)
        scope = digest(
            encoded(
                {
                    "schema": SCHEMA,
                    "engine": ENGINE_CONTRACT_VERSION,
                    "train_sha256": train[0].sha256,
                    "config": asdict(config),
                    "catalog": specs,
                    "gate": "positive and above trend at both costs, no stop, dd <= hold",
                }
            )
        )
        trials = []
        for spec in specs:
            m = measures(train, lambda spec=spec: TenureSignal(**spec))
            trials.append({"spec": spec, "metrics": m, "passed": all(_gate(m[c], benchmark[c]) for c in m)})
        winner = min(
            (r for r in trials if r["passed"]),
            key=lambda r: (
                -D(r["metrics"]["double_cost"]["net_return"]),
                D(r["metrics"]["double_cost"]["max_drawdown"]),
                D(r["metrics"]["double_cost"]["turnover_over_initial_cash"]),
                r["spec"]["lookback"],
                r["spec"]["max_target_sessions"],
            ),
            default=None,
        )
        selected = winner["spec"] if winner else None
        evidence = digest(encoded({"scope": scope, "controls": benchmark, "trials": trials, "selected": selected}))
        # Only after the frozen training selection do we calculate evaluation results.
        test = segment(test_start, test_end)
        compare = controls(test)
        chosen = measures(test, lambda selected=selected: TenureSignal(**selected) if selected else Strategy("cash"))
        passed = selected is not None and all(
            _gate(chosen[c], compare[c]) and D(chosen[c]["net_return"]) >= D(compare[c]["hold"]["net_return"])
            for c in chosen
        )
        folds.append(
            {
                "train_through": str(train[0].bars[-1].day),
                "evaluate_from": str(test[0].bars[0].day),
                "evaluate_through": str(test[0].bars[-1].day),
                "training_scope_sha256": scope,
                "training_evidence_sha256": evidence,
                "training_controls": benchmark,
                "training_trials": trials,
                "selected": selected,
                "evaluation_sha256": test[0].sha256,
                "evaluation_controls": compare,
                "evaluation_selected": chosen,
                "evaluation_gate_pass": passed,
            }
        )
    return {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        **identity,
        "plan": {"min_train": min_train, "test_size": test_size, "gap": gap},
        "catalog": specs,
        "folds": folds,
        "passed_folds": sum(f["evaluation_gate_pass"] for f in folds),
        "status": "research_gate_pass_not_approved"
        if all(f["evaluation_gate_pass"] for f in folds)
        else "not_promoted",
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "limitations": "Single-instrument daily target signals, not actual guaranteed holding duration or live trading. "
        "The supplied session/fee assumptions are not independently certified exchange inputs. "
        "Chronological holdouts are retrospective; no claim of external preregistration or profitable performance.",
    }


def verify_study(snapshot, report, *, market=None):
    try:
        if report["schema"] != SCHEMA:
            return False
        return (
            decision_study(
                snapshot, config=Config(**report["config"]), source=report["source"], market=market, **report["plan"]
            )
            == report
        )
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def learn_training(snapshot, report, db_path: Path, *, market=None, budget=MAX_BUDGET):
    """Import verified, frozen training outcomes only, bounded and idempotent."""
    if type(budget) is not int or not 0 <= budget <= MAX_BUDGET:
        raise ValueError("budget must be 0..72")
    if not verify_study(snapshot, report, market=market):
        raise ValueError("study must reproduce before learning")
    try:
        from agh_cgk import __version__ as version
        from agh_cgk.experiments import Design
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("install optional CGK runtime for training receipts") from exc
    if version != "1.2.0":
        raise ValueError("tested CGK 1.2.0 required")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()) or (budget == 0 and not db_path.is_file()):
        raise ValueError("regular local SQLite journal required; audit needs existing file")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger = TaskLedger(db_path)
    design = Design((("lookback", LOOKBACKS), ("max_target_sessions", TENURES)))
    remaining = budget
    receipts = []
    for fold in report["folds"]:
        scope, evidence = fold["training_scope_sha256"], fold["training_evidence_sha256"]
        project = "evoquant:duration:" + scope
        gates = {
            (r["spec"]["lookback"], r["spec"]["max_target_sessions"]): r["passed"] for r in fold["training_trials"]
        }

        def gate(case, gates=gates):
            return gates[(case["lookback"], case["max_target_sessions"])]

        expected = {
            design.sample(scope, case): (STRATEGY, None if gate(case) else "experiment_failure")
            for case in design.cases()
        }
        fact = Fact("duration_training", "evidence_sha256", evidence, "replayed-local-training", 0)
        prior = ledger.recall(project, fact.subject, fact.relation, as_of=0)
        if prior is not None and prior != fact:
            raise ValueError("CGK training evidence mismatch")

        def audit(project=project, expected=expected):
            with closing(sqlite3.connect(db_path)) as db:
                rows = db.execute(
                    "SELECT sample,strategy,problem FROM attempts WHERE project=? AND goal=?", (project, GOAL)
                ).fetchall()
            actual = {s: (st, p) for s, st, p in rows}
            if len(actual) != len(rows) or any(expected.get(s) != outcome for s, outcome in actual.items()):
                raise ValueError("CGK training journal differs from replay")
            return len(actual)

        before = audit()
        if before and prior is None:
            raise ValueError("training receipts lack evidence identity")
        effects = []
        if remaining and before < len(expected):
            if prior is None:
                ledger.remember(project, fact)
            effects = ledger.experiment(
                project, GOAL, STRATEGY, scope, design, gate, budget=min(remaining, len(expected) - before)
            )
        else:
            effects = ledger.experiment(project, GOAL, STRATEGY, scope, design, gate, budget=0)
        after = audit()
        if not 0 <= after - before <= remaining:
            raise ValueError("concurrent journal changes; retry audit")
        remaining -= after - before
        receipts.append(
            {
                "training_scope_sha256": scope,
                "training_evidence_sha256": evidence,
                "recorded": after,
                "expected": len(expected),
                "contrasts": [{**asdict(e), "direction": e.direction} for e in effects],
            }
        )
    return {
        "schema": "evoquant.decision-training-receipts/1",
        "cgk_version": version,
        "new_receipts": budget - remaining,
        "remaining_budget": remaining,
        "complete": all(r["recorded"] == r["expected"] for r in receipts),
        "folds": receipts,
        "holdout_ingested": False,
        "selection_modified": False,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
    }
