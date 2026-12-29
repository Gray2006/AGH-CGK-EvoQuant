"""Finite, replayable training-only symbolic factor mining.

An explicit grammar builds new Boolean structures from approved trailing
indicators. It does not evaluate arbitrary user code, search holdout data,
or automatically deploy any candidate.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot
from .engine import Config, Strategy, run
from .factor_family import training_scope
from .market import MarketData
from .report import digest, encoded
from .strategy_dsl import MAX_WINDOW, SCHEMA, ExpressionStrategy, _decimal
from .strategy_research import MAX_FACTOR_WORK, MAX_WORK, _factor_work, _gate, _identity
from .walkforward import stress_config

CATALOG_SCHEMA = "evoquant.factor-mining-catalog/1"
REPORT_SCHEMA = "evoquant.factor-mining-report/1"
DEFAULT_CONFIG = Config()
MAX_ATOMS = 12
MAX_CANDIDATES = 96
D = Decimal

# The names are templates, not user expressions. The distinct roles prohibit
# trivially competing indicators (e.g. two trend predicates) in one structure.
_ROLES = {
    "sma_above": "trend",
    "ema_above": "trend",
    "sma_below": "trend",
    "ema_below": "trend",
    "momentum_above": "momentum",
    "momentum_below": "momentum",
    "lag_breakout": "momentum",
    "rsi_above": "oscillator",
    "rsi_below": "oscillator",
    "volatility_below": "volatility",
}
_THRESHOLDS = {
    "momentum_above": (D("-1"), D("1")),
    "momentum_below": (D("-1"), D("1")),
    "rsi_above": (D("0"), D("100")),
    "rsi_below": (D("0"), D("100")),
    "volatility_below": (D("0"), D("1")),
}


@dataclass(frozen=True)
class Candidate:
    """A fixed safe expression and its canonical grammar derivation."""

    strategy: ExpressionStrategy
    structure: tuple
    atoms: tuple[int, ...]

    def description(self) -> dict:
        return {
            "candidate": self.strategy.compiled().identity,
            "spec": self.strategy.spec(),
            "structure": _json_structure(self.structure),
            "atom_indices": list(self.atoms),
            "terms": len(self.atoms),
            "warmup": self.strategy.compiled().warmup,
        }


def default_mining_catalog() -> dict:
    return {
        "schema": CATALOG_SCHEMA,
        "factors": [
            {"kind": "sma_above", "window": 20},
            {"kind": "momentum_above", "window": 5, "threshold": "0"},
            {"kind": "rsi_below", "window": 5, "threshold": "80"},
            {"kind": "volatility_below", "window": 5, "threshold": "0.02"},
        ],
        "operators": ["and", "or"],
        "max_terms": 3,
        "candidate_budget": 64,
        "training_blocks": 2,
    }


def _atom(factor: dict) -> dict:
    if type(factor) is not dict or type(factor.get("kind")) is not str or factor["kind"] not in _ROLES:
        raise ValueError("unknown mining factor template")
    kind = factor["kind"]
    required = {"kind", "window", "threshold"} if kind in _THRESHOLDS else {"kind", "window"}
    if set(factor) != required:
        raise ValueError("invalid factor template fields")
    n = factor["window"]
    if type(n) is not int or not 2 <= n <= MAX_WINDOW:
        raise ValueError("mining window must be integer 2..120")
    result = {"kind": kind, "window": n}
    if kind in _THRESHOLDS:
        threshold = _decimal(factor["threshold"])
        low, high = _THRESHOLDS[kind]
        if not low < D(threshold) < high:
            raise ValueError("factor threshold must be inside supported bounds")
        result["threshold"] = threshold
    return result


def _render_atom(factor: dict) -> str:
    kind, n = factor["kind"], factor["window"]
    if kind in {"sma_above", "ema_above", "sma_below", "ema_below"}:
        indicator, direction = kind.split("_")
        return f"close {'>' if direction == 'above' else '<'} {indicator}({n})"
    if kind == "lag_breakout":
        return f"close > lag({n})"
    indicator, direction = kind.split("_")
    return f"{indicator}({n}) {'>' if direction == 'above' else '<'} {factor['threshold']}"


def _json_structure(tree: tuple) -> list:
    return [item if not isinstance(item, tuple) else _json_structure(item) for item in tree]


def _render(tree: tuple, factors: list[dict]) -> str:
    if tree[0] == "atom":
        return _render_atom(factors[tree[1]])
    return "(" + f" {tree[0]} ".join(_render(child, factors) for child in tree[1:]) + ")"


def enumerate_candidates(catalog: dict) -> tuple[dict, tuple[Candidate, ...]]:
    required = {"schema", "factors", "operators", "max_terms", "candidate_budget", "training_blocks"}
    if type(catalog) is not dict or set(catalog) != required or catalog["schema"] != CATALOG_SCHEMA:
        raise ValueError("invalid mining catalog")
    raw = catalog["factors"]
    if type(raw) is not list or not 2 <= len(raw) <= MAX_ATOMS:
        raise ValueError("declare 2..12 factor templates")
    factors = sorted((_atom(x) for x in raw), key=encoded)
    if len({encoded(x) for x in factors}) != len(factors):
        raise ValueError("duplicate canonical factor template")
    roles = tuple(_ROLES[f["kind"]] for f in factors)
    if len(set(roles)) < 2:
        raise ValueError("mining requires at least two distinct factor roles")
    ops = catalog["operators"]
    if (
        type(ops) is not list
        or not 1 <= len(ops) <= 2
        or any(type(x) is not str or x not in {"and", "or"} for x in ops)
        or len(ops) != len(set(ops))
    ):
        raise ValueError("operators must be unique and/or")
    ops = sorted(ops)
    terms, budget, blocks = (catalog[k] for k in ("max_terms", "candidate_budget", "training_blocks"))
    if (
        type(terms) is not int
        or not 2 <= terms <= 3
        or type(budget) is not int
        or not 1 <= budget <= MAX_CANDIDATES
        or type(blocks) is not int
        or not 2 <= blocks <= 4
    ):
        raise ValueError("expected max_terms 2..3, budget 1..96, training_blocks 2..4")
    normalized = {
        "schema": CATALOG_SCHEMA,
        "factors": factors,
        "operators": ops,
        "max_terms": terms,
        "candidate_budget": budget,
        "training_blocks": blocks,
    }
    # Count before compiling; fail closed rather than silently truncating the
    # grammar or changing which structures were considered.
    subsets = []
    count = len(factors)
    for size in range(2, terms + 1):
        for indices in combinations(range(len(factors)), size):
            if len({roles[i] for i in indices}) != size:
                continue
            subsets.append(indices)
            count += len(ops) + (6 if size == 3 and len(ops) == 2 else 0)
    if count > budget:
        raise ValueError("complete grammar exceeds candidate_budget; shrink factor search space")
    trees: list[tuple[tuple, tuple[int, ...]]] = [(("atom", i), (i,)) for i in range(len(factors))]
    for indices in subsets:
        atoms = tuple(("atom", i) for i in indices)
        for op in ops:
            trees.append(((op, *atoms), indices))
        # With three distinct roles and both operators, generate each unique
        # grouping of two factors joined by one operator plus a singleton.
        if len(indices) == 3 and len(ops) == 2:
            for inner, outer in (("and", "or"), ("or", "and")):
                for singleton in atoms:
                    pair = tuple(x for x in atoms if x != singleton)
                    children = sorted(((inner, *pair), singleton))
                    trees.append(((outer, *children), indices))
    result = []
    seen = set()
    for tree, indices in trees:
        spec = {"schema": SCHEMA, "expression": _render(tree, factors), "parameters": {}}
        strategy = ExpressionStrategy.from_spec(spec)
        identity = strategy.compiled().identity
        if identity in seen:
            raise ValueError("duplicate compiled mining candidate")
        seen.add(identity)
        result.append(Candidate(strategy, tree, indices))
    return normalized, tuple(result)


def mine(
    snapshot: Snapshot,
    catalog: dict,
    config: Config = DEFAULT_CONFIG,
    *,
    source: str = "user_csv",
    market: MarketData | None = None,
) -> dict:
    """Enumerate and score the entire finite grammar using training data only."""
    identity = _identity(snapshot, config, source, market)
    normalized, candidates = enumerate_candidates(catalog)
    n = len(snapshot.bars)
    count = normalized["training_blocks"]
    warmup = max(20, *(c.strategy.compiled().warmup for c in candidates))
    if n // count < warmup + 2:
        raise ValueError("every training block needs full grammar warmup plus two sessions")
    work = 2 * n * (len(candidates) + 2)
    factors = 2 * n * (sum(_factor_work(c.strategy) for c in candidates) + 20)
    if work > MAX_WORK or factors > MAX_FACTOR_WORK:
        raise ValueError("mining work budget exceeded")
    stress = stress_config(config)
    policy = market.execution if market else None
    stress_policy = (
        replace(policy, buy_fee_bps=policy.buy_fee_bps * 2, sell_fee_bps=policy.sell_fee_bps * 2) if policy else None
    )
    if stress_policy:
        stress_policy.validate(n)

    blocks = []
    segments = []
    for i in range(count):
        start, stop = i * n // count, (i + 1) * n // count
        segment = Snapshot(
            snapshot.bars[start:stop],
            digest(encoded({"input": snapshot.sha256, "start": start, "stop": stop})),
            b"",
        )
        base_exec = replace(policy, sessions=policy.sessions[start:stop]) if policy else None
        doubled_exec = replace(stress_policy, sessions=stress_policy.sessions[start:stop]) if stress_policy else None
        segments.append((segment, base_exec, doubled_exec))
        blocks.append(
            {
                "start": start,
                "stop": stop,
                "first": str(segment.bars[0].day),
                "last": str(segment.bars[-1].day),
                "input_sha256": segment.sha256,
                "comparators": {
                    label: {
                        key: run(segment, ctx, Strategy(key), execution=execution)["metrics"]
                        for key in ("cash", "trend")
                    }
                    for label, ctx, execution in (
                        ("base", config, base_exec),
                        ("double_cost", stress, doubled_exec),
                    )
                },
            }
        )

    records = []
    ranking = []
    scope = training_scope(snapshot, config, market, normalized, source)
    previous = digest(encoded({"schema": REPORT_SCHEMA, "scope_sha256": scope, "grammar": normalized}))
    for candidate in candidates:
        tests = [
            {
                label: run(segment, ctx, candidate.strategy, execution=execution)["metrics"]
                for label, ctx, execution in (
                    ("base", config, base_exec),
                    ("double_cost", stress, doubled_exec),
                )
            }
            for segment, base_exec, doubled_exec in segments
        ]
        all_metrics = [m for trial in tests for m in trial.values()]
        eligible = all(_gate(m) for m in all_metrics)
        worst = min(D(m["net_return"]) for m in all_metrics)
        drawdown = max(D(m["max_drawdown"]) for m in all_metrics)
        turnover = max(D(m["turnover_over_initial_cash"]) for m in all_metrics)
        body = {
            **candidate.description(),
            "training_blocks": tests,
            "eligible": eligible,
            "worst_training_return": str(worst),
            "worst_training_drawdown": str(drawdown),
            "worst_training_turnover": str(turnover),
        }
        receipt = digest(encoded({"previous": previous, "sequence": len(records) + 1, "record": body}))
        records.append({**body, "receipt_sha256": receipt})
        previous = receipt
        if eligible:
            ranking.append((worst.copy_negate(), drawdown, turnover, len(candidate.atoms), body["candidate"]))
    ranking.sort()
    selected = ranking[0][-1] if ranking else None
    winner = next((r["spec"] for r in records if r["candidate"] == selected), None)
    return {
        "schema": REPORT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        **identity,
        "catalog": normalized,
        "training_scope_sha256": scope,
        "training_first": str(snapshot.bars[0].day),
        "training_cutoff": str(snapshot.bars[-1].day),
        "training_sessions": n,
        "candidate_count": len(records),
        "training_backtests": 2 * count * len(records),
        "comparator_backtests": 4 * count,
        "blocks": blocks,
        "records": records,
        "eligible_ranking": [key[-1] for key in ranking],
        "selected_candidate": selected,
        "selected_spec": winner,
        "training_receipt_sha256": previous,
        "holdout_accessed": False,
        "model_calls": 0,
        "model_tokens": 0,
        "automatic_deployment": False,
        "warning": (
            "Finite complete grammar search; ALL supplied sessions are training. Each chronological training block "
            "resets cash and warms up independently. Blocks are not statistically independent validation. Eligibility "
            "requires a fill, nonnegative net return and no risk stop in every base/double-cost training block; "
            "rank worst return descending, worst drawdown, turnover and complexity ascending, then identity. "
            "This is a mined training candidate only, not profitability, a new financial theory, or deployment evidence."
        ),
    }


def verify_mining(snapshot: Snapshot, report: dict, *, market: MarketData | None = None) -> bool:
    try:
        if type(report) is not dict or report.get("schema") != REPORT_SCHEMA:
            return False
        expected = mine(snapshot, report["catalog"], Config(**report["config"]), source=report["source"], market=market)
        return encoded(expected) == encoded(report)
    except (ValueError, KeyError, TypeError):
        return False
