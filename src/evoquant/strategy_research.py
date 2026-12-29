"""Reproducible, bounded strategy-expression research. No live execution channel."""

from __future__ import annotations

import itertools
import json
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot, synthetic
from .engine import Config, Strategy, run
from .factor_family import FAMILY_SCHEMA, catalog_candidates, select_family, training_evidence, training_scope
from .market import MarketData
from .report import digest, encoded
from .strategy_dsl import MAX_PARAMS, SCHEMA, ExpressionStrategy, _decimal
from .walkforward import Fold, stress_config

D = Decimal
GRID_SCHEMA = "evoquant.expression-grid/1"
RUN_SCHEMA = "evoquant.expression-run/1"
STUDY_SCHEMA = "evoquant.expression-study/1"
ROBUST_SCHEMA = "evoquant.expression-robust-study/1"
MAX_CANDIDATES = 16
MAX_WORK = 1_500_000
MAX_FACTOR_WORK = 20_000_000
DEFAULT_CONFIG = Config()
REPORT_LIMIT = 64 * 1024 * 1024


def read_object(path: Path, limit: int = 64 * 1024) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("JSON input must be a regular bounded file")

    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("duplicate JSON key")
            obj[k] = v
        return obj

    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("JSON exceeds size limit")
        obj = json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid bounded JSON") from exc
    if type(obj) is not dict:
        raise ValueError("expected JSON object")
    return obj


def write_report(path: Path, report: dict) -> None:
    raw = encoded(report)
    if len(raw) > REPORT_LIMIT:
        raise ValueError("report exceeds verification size limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(raw)


def candidates(grid: dict) -> tuple[dict, tuple[ExpressionStrategy, ...]]:
    if type(grid) is not dict or set(grid) != {"schema", "expression", "parameters"} or grid["schema"] != GRID_SCHEMA:
        raise ValueError("invalid expression grid schema")
    params = grid["parameters"]
    if type(params) is not dict or not 1 <= len(params) <= MAX_PARAMS:
        raise ValueError("grid requires 1..8 declared parameter dimensions")
    dimensions = {}
    count = 1
    for name in sorted(params):
        values = params[name]
        if type(values) is not list or not 1 <= len(values) <= MAX_CANDIDATES:
            raise ValueError("grid dimensions must be bounded explicit arrays with 1..16 entries")
        normalized = [_decimal(x) for x in values]
        if len(set(normalized)) != len(normalized):
            raise ValueError("duplicate parameter values in grid")
        count *= len(normalized)
        if count > MAX_CANDIDATES:
            raise ValueError("grid exceeds 16 declared candidates")
        dimensions[name] = sorted(normalized, key=D)
    if count < 2:
        raise ValueError("grid must contain at least two candidates")
    normalized_grid = {"schema": GRID_SCHEMA, "expression": grid["expression"], "parameters": dimensions}
    variants = []
    identities = set()
    for values in itertools.product(*dimensions.values()):
        spec = {
            "schema": SCHEMA,
            "expression": grid["expression"],
            "parameters": dict(zip(dimensions, values, strict=True)),
        }
        variant = ExpressionStrategy.from_spec(spec)
        identity = variant.compiled().identity
        if identity in identities:
            raise ValueError("multiple candidates compile to the same bound expression")
        identities.add(identity)
        variants.append(variant)
    return normalized_grid, tuple(variants)


def _identity(snapshot: Snapshot, config: Config, source: str, market: MarketData | None) -> dict:
    if source not in {"synthetic", "user_csv", "market_profile"} or (source == "market_profile") != (
        market is not None
    ):
        raise ValueError("invalid source")
    if len(snapshot.bars) < 2 or len(snapshot.bars) > 20000:
        raise ValueError("invalid session count")
    if source == "synthetic" and snapshot.raw != synthetic().raw:
        raise ValueError("synthetic source must match built-in fixture")
    config.values()
    result = {"source": source, "input_sha256": snapshot.sha256, "config": asdict(config)}
    if market:
        if snapshot != market.snapshot or D(config.fee_bps) or D(config.fee_fixed) != D(market.profile.fixed_fee):
            raise ValueError("simulation requires exact declared market data and fee profile")
        result["market_profile"] = asdict(market.profile)
        result["profile_sha256"] = market.profile_sha256
        result["market_data_sha256"] = market.data_sha256
    return result


def _factor_work(strategy: ExpressionStrategy) -> int:
    return 1 + sum(n * (2 if name in {"rsi", "volatility"} else 1) for name, n in strategy.compiled().indicators)


def _metadata(strategy: ExpressionStrategy) -> dict:
    c = strategy.compiled()
    return {
        "spec": strategy.spec(),
        "bound_expression_sha256": c.identity,
        "warmup_closes": c.warmup,
        "indicators": [list(x) for x in c.indicators],
    }


def _signals(snapshot: Snapshot, strategy: ExpressionStrategy) -> list[dict]:
    compiled = strategy.compiled()
    history = []
    signals = []
    for bar in snapshot.bars:
        history.append(bar.close)
        signal, factors = compiled.evaluate(history, include_factors=True)
        signals.append(
            {
                "date": str(bar.day),
                "ready": signal is not None,
                "target": "warmup" if signal is None else "long" if signal else "cash",
                "factors": factors,
            }
        )
    return signals


def expression_report(
    snapshot: Snapshot,
    strategy: ExpressionStrategy,
    config: Config = DEFAULT_CONFIG,
    *,
    source: str = "user_csv",
    market: MarketData | None = None,
) -> dict:
    identity = _identity(snapshot, config, source, market)
    execution = market.execution if market else None
    if 2 * len(snapshot.bars) * _factor_work(strategy) > MAX_FACTOR_WORK:
        raise ValueError("expression exceeds bounded indicator work budget")
    signals = _signals(snapshot, strategy)
    result = run(snapshot, config, strategy, execution=execution)
    # This separate report contract preserves every existing versioned legacy report.
    result["strategy"] = strategy.spec()
    if market:
        by_day = {str(b.day): pair for b, pair in zip(snapshot.bars, market.sessions, strict=True)}
        for rows in (result["orders"], result["fills"]):
            for row in rows:
                row["signal_close_at_declared"] = by_day[row["signal_date"]][1]
                row["execution_open_at"] = by_day[row["date"]][0]
    return {
        "schema": RUN_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        **identity,
        "strategy": _metadata(strategy),
        "signals": signals,
        "research_status": "evaluated"
        if any(x["ready"] for x in signals[:-1])
        else "insufficient_warmup_for_execution",
        "ready_sessions": sum(x["ready"] for x in signals),
        "executable_signal_sessions": sum(x["ready"] for x in signals[:-1]),
        "result": result,
        "comparators": {
            name: run(snapshot, config, Strategy(name), execution=execution)["metrics"]
            for name in ("cash", "hold", "trend")
        },
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Trailing completed closes only; warmup stays in cash; later open execution. "
        "Declared daily simulation; supplied close timestamps are not independent vendor availability evidence. "
        "Not market profitability, live orders or a certified exchange calendar.",
    }


def _plan(n: int, warmup: int, train: int, test: int, gap: int) -> tuple[Fold, ...]:
    if any(type(x) is not int for x in (train, test, gap)) or not 1 <= gap <= 120:
        raise ValueError("integer train/test sizes and purge gap 1..120 are required")
    if train < warmup + 2 or test < warmup + 2:
        raise ValueError("every training/holdout segment needs full indicator warmup plus two sessions")
    plan = tuple(Fold(start - gap, start, start + test) for start in range(train + gap, n - test + 1, test))
    if not 2 <= len(plan) <= 8:
        raise ValueError("expected 2..8 nonoverlapping holdout folds")
    return plan


def _gate(metrics: dict) -> bool:
    return metrics["fills"] > 0 and not metrics["risk_stopped"] and D(metrics["net_return"]) >= 0


def expression_study(
    snapshot: Snapshot,
    grid: dict,
    config: Config = DEFAULT_CONFIG,
    *,
    source: str = "user_csv",
    market: MarketData | None = None,
    min_train: int = 80,
    test_size: int = 60,
    gap: int = 1,
    robust: bool = False,
    family: bool = False,
) -> dict:
    if type(robust) is not bool or type(family) is not bool or (family and not robust):
        raise ValueError("invalid study mode; factor families require robust selection")
    from .robustness import block_summary, paired_excess, plateau

    identity = _identity(snapshot, config, source, market)
    groups = ()
    if family:
        normalized_grid, groups = catalog_candidates(grid)
        variants = tuple(v for group in groups for v in group.variants)
    else:
        normalized_grid, variants = candidates(grid)
    warmup = max(max(s.compiled().warmup for s in variants), 20)
    plan = _plan(len(snapshot.bars), warmup, min_train, test_size, gap)
    work = sum(2 * len(variants) * f.train_end + 8 * (f.test_end - f.test_start) for f in plan)
    if work > MAX_WORK:
        raise ValueError("declared study exceeds bounded bar-strategy work budget")
    factor_work = sum(
        2 * sum(_factor_work(v) for v in variants) * f.train_end
        + 2 * max(_factor_work(v) for v in variants) * (f.test_end - f.test_start)
        for f in plan
    )
    if factor_work > MAX_FACTOR_WORK:
        raise ValueError("study exceeds bounded indicator work budget")
    stressed = stress_config(config)
    stress_exec = None
    if market:
        stress_exec = replace(
            market.execution,
            buy_fee_bps=market.execution.buy_fee_bps * 2,
            sell_fee_bps=market.execution.sell_fee_bps * 2,
        )
        stress_exec.validate(len(snapshot.bars))

    def segment(start: int, stop: int, stress: bool = False):
        # Bind every independent cash-start slice to exact full input and boundaries.
        s = Snapshot(
            snapshot.bars[start:stop], digest(encoded({"input": snapshot.sha256, "start": start, "end": stop})), b""
        )
        policy = (stress_exec if stress else market.execution) if market else None
        return s, replace(policy, sessions=policy.sessions[start:stop]) if policy else None

    folds = []
    for fold in plan:
        train, train_policy = segment(0, fold.train_end)
        _, train_stress_policy = segment(0, fold.train_end, True)
        trials = []
        for v in variants:
            base = run(train, config, v, execution=train_policy)["metrics"]
            cost = run(train, stressed, v, execution=train_stress_policy)["metrics"]
            trials.append(
                {
                    "candidate": v.compiled().identity,
                    "base": base,
                    "double_cost": cost,
                    "eligible": _gate(base) and _gate(cost),
                }
            )
        eligible = [i for i, t in enumerate(trials) if t["eligible"]]
        # Choose only from training. Prefer the worse of base and stress return, then drawdown.
        index = min(
            eligible,
            key=lambda i: (
                -min(D(trials[i]["base"]["net_return"]), D(trials[i]["double_cost"]["net_return"])),
                D(trials[i]["base"]["max_drawdown"]),
                variants[i].compiled().identity,
            ),
            default=None,
        )
        if family:
            index, family_records = select_family(groups, trials)
        elif robust:
            index, plateau_records = plateau(normalized_grid, variants, trials)
        selected = variants[index] if index is not None else Strategy("cash")
        results = {}
        paired = {}
        test, test_policy = segment(fold.test_start, fold.test_end)
        _, test_stress_policy = segment(fold.test_start, fold.test_end, True)
        for label, c, policy in (("base", config, test_policy), ("double_cost", stressed, test_stress_policy)):
            runs = {
                name: run(test, c, strategy, execution=policy)
                for name, strategy in (
                    ("candidate", selected),
                    ("cash", Strategy("cash")),
                    ("hold", Strategy("hold")),
                    ("trend20", Strategy("trend", 20)),
                )
            }
            results[label] = {name: result["metrics"] for name, result in runs.items()}
            if robust:
                paired[label] = paired_excess(runs["candidate"], runs["trend20"], c.initial_cash)
        folds.append(
            {
                **asdict(fold),
                "training_sha256": train.sha256,
                "holdout_sha256": test.sha256,
                "train_last": str(train.bars[-1].day),
                "holdout_first": str(test.bars[0].day),
                "holdout_last": str(test.bars[-1].day),
                "selected_candidate": None if index is None else trials[index]["candidate"],
                "training_trials": trials,
                "holdout": results,
                "holdout_review": {
                    "base_eligible": index is not None and _gate(results["base"]["candidate"]),
                    "double_cost_eligible": index is not None and _gate(results["double_cost"]["candidate"]),
                    "passes_both": index is not None
                    and _gate(results["base"]["candidate"])
                    and _gate(results["double_cost"]["candidate"]),
                },
            }
        )
        if family:
            folds[-1]["family_training"] = family_records
            selected_id = folds[-1]["selected_candidate"]
            scope = training_scope(train, config, market, normalized_grid, source)
            folds[-1]["training_scope_sha256"] = scope
            folds[-1]["training_evidence_sha256"] = training_evidence(scope, trials, family_records, selected_id)
            folds[-1]["selected_family"] = next(
                (g.name for g in groups if any(v.compiled().identity == selected_id for v in g.variants)), None
            )
        elif robust:
            folds[-1]["plateau"] = plateau_records
        if robust:
            folds[-1]["paired_daily_excess_vs_trend20"] = paired
    summary = {}
    for regime in ("base", "double_cost"):
        summaries = [f["holdout"][regime] for f in folds]
        summary[regime] = {
            "folds": len(folds),
            "candidate_selected_folds": sum(f["selected_candidate"] is not None for f in folds),
            "candidate_nonzero_fill_folds": sum(
                f["selected_candidate"] is not None and x["candidate"]["fills"] > 0
                for f, x in zip(folds, summaries, strict=True)
            ),
            "beats_trend20": sum(
                f["selected_candidate"] is not None
                and x["candidate"]["fills"] > 0
                and D(x["candidate"]["net_return"]) > D(x["trend20"]["net_return"])
                for f, x in zip(folds, summaries, strict=True)
            ),
            "risk_stops": sum(x["candidate"]["risk_stopped"] for x in summaries),
        }
    result = {
        "schema": FAMILY_SCHEMA if family else ROBUST_SCHEMA if robust else STUDY_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        **identity,
        "grid": normalized_grid,
        "grid_sha256": digest(encoded(normalized_grid)),
        "candidates": [_metadata(v) for v in variants],
        "parameters": {"min_train": min_train, "test_size": test_size, "gap": gap},
        "plan": [asdict(f) for f in plan],
        "folds": folds,
        "summary": summary,
        "training_trials": 2 * len(variants) * len(folds),
        "test_backtests": 8 * len(folds),
        "bar_strategy_budget": work,
        "estimated_indicator_work": factor_work,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Chronological purged, nonoverlapping holdouts; each segment starts in cash and warms up independently. "
        "Training alone chooses a cost-stressed nonzero-fill candidate or cash. Descriptive metrics only; "
        "not independent statistical samples, multiplicity correction, market profitability or deployment approval.",
    }

    if robust:
        result["robust_protocol"] = {
            "selection": "interior_neighbourhood_worst_cost_return",
            "maximum_local_return_spread": "0.05",
            "baseline": "trend20",
            "pairing": "same-session simple net equity returns including cash and warmup",
            "policy_selected_folds": sum(f["selected_candidate"] is not None for f in folds),
            "policy_cash_fallback_folds": sum(f["selected_candidate"] is None for f in folds),
            "paired_block_evidence": {
                regime: block_summary([f["paired_daily_excess_vs_trend20"][regime] for f in folds])
                for regime in ("base", "double_cost")
            },
            "statistical_inference": False,
            "deployment_approved": False,
        }
        result["warning"] += (
            " Interior plateaus only; every immediate neighbour must pass training gates. Paired blocks are descriptive, not confidence intervals or multiple-testing control."
        )
    if family:
        result["catalog"] = result.pop("grid")
        result["catalog_sha256"] = result.pop("grid_sha256")
        result["family_protocol"] = {
            "selection": "global_training_only_competition_across_local_plateau_winners",
            "families": len(groups),
            "total_declared_candidates": len(variants),
            "evaluated_holdout_candidate_policies_per_fold": 1,
            "multiplicity_status": "not_inferred_from_dependent_chronological_folds",
            "training_receipts": "training content and selection only; no holdout content, no CGK write",
            "automatic_deployment": False,
        }
        result["warning"] += (
            " Multiple predeclared families compete only in training. Each holdout evaluates the single selected policy or cash; not independent hypotheses or corrected statistical significance."
        )
    return result


def verify_expression(snapshot: Snapshot, report: dict, market: MarketData | None = None) -> bool:
    config = Config(**report["config"])
    if report["schema"] == RUN_SCHEMA:
        rebuilt = expression_report(
            snapshot,
            ExpressionStrategy.from_spec(report["strategy"]["spec"]),
            config,
            source=report["source"],
            market=market,
        )
    elif report["schema"] in {STUDY_SCHEMA, ROBUST_SCHEMA, FAMILY_SCHEMA}:
        rebuilt = expression_study(
            snapshot,
            report["catalog"] if report["schema"] == FAMILY_SCHEMA else report["grid"],
            config,
            source=report["source"],
            market=market,
            robust=report["schema"] in {ROBUST_SCHEMA, FAMILY_SCHEMA},
            family=report["schema"] == FAMILY_SCHEMA,
            **report["parameters"],
        )
    else:
        return False
    return encoded(report) == encoded(rebuilt)
