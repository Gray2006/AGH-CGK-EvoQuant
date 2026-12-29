"""Expanding-window research with explicit purge gaps, fixed cost stress and replay.

No agent, network, private dependency, or automatic approval is required.
A caller can supply a predeclared external split plan; all boundaries are checked.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from decimal import Decimal, localcontext

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot, synthetic
from .engine import Config, Strategy, run
from .market import MarketData
from .report import digest, encoded
from .research import DEFAULT_CONFIG, LOOKBACKS, subset

BASELINE = 20


@dataclass(frozen=True)
class Fold:
    train_end: int  # training prefix [0, train_end)
    test_start: int
    test_end: int  # testing [test_start, test_end)


def expanding_plan(n: int, *, min_train: int = 100, test_size: int = 60, gap: int = 1) -> tuple[Fold, ...]:
    if any(type(x) is not int for x in (n, min_train, test_size, gap)):
        raise ValueError("integer window parameters required")
    if min_train < 41 or test_size < 41 or not 1 <= gap <= 120:
        raise ValueError("train/test windows must be >=41; gap must be 1..120")
    return tuple(
        Fold(start - gap, start, start + test_size) for start in range(min_train + gap, n - test_size + 1, test_size)
    )


def _check_plan(n: int, plan: tuple[Fold, ...], gap: int) -> None:
    if type(gap) is not int or not 1 <= gap <= 120 or not 2 <= len(plan) <= 12:
        raise ValueError("expected 2..12 folds and gap 1..120")
    prev_test_end = 0
    prev_train_end = 0
    for fold in plan:
        if not isinstance(fold, Fold) or any(type(x) is not int for x in asdict(fold).values()):
            raise ValueError("invalid fold")
        if not (
            41 <= fold.train_end <= fold.test_start - gap
            and fold.train_end > prev_train_end
            and prev_test_end <= fold.test_start
            and 41 <= fold.test_end - fold.test_start
            and fold.test_end <= n
        ):
            raise ValueError("fold violates chronology, purge gap, warmup or test non-overlap")
        prev_train_end = fold.train_end
        prev_test_end = fold.test_end


def stress_config(config: Config) -> Config:
    values = asdict(config)
    for name in ("fee_fixed", "fee_bps", "slippage_bps"):
        values[name] = format(Decimal(values[name]) * 2, "f")
    stressed = Config(**values)
    stressed.values()  # fail closed instead of silently omitting stress
    return stressed


def _returns(result: dict, initial: str) -> list[str | None]:
    with localcontext() as ctx:
        ctx.prec = 40
        previous = Decimal(initial)
        rows = []
        for point in result["curve"]:
            current = Decimal(point["equity"])
            rows.append(str(current / previous - 1) if previous > 0 else None)
            previous = current
        return rows


def _subtract(a: list, b: list) -> list:
    with localcontext() as ctx:
        ctx.prec = 40
        return [
            str(Decimal(x) - Decimal(y)) if x is not None and y is not None else None for x, y in zip(a, b, strict=True)
        ]


def walkforward(
    snapshot: Snapshot,
    *,
    config: Config = DEFAULT_CONFIG,
    plan: tuple[Fold, ...] | None = None,
    min_train: int = 100,
    test_size: int = 60,
    gap: int = 1,
    source: str = "user_csv",
    market: MarketData | None = None,
) -> dict:
    if source not in {"synthetic", "user_csv", "market_profile"} or (source == "market_profile") != (
        market is not None
    ):
        raise ValueError("unknown source")
    if source == "synthetic" and snapshot.raw != synthetic().raw:
        raise ValueError("synthetic source must match built-in fixture")
    config.values()
    stressed = stress_config(config)
    if market is not None:
        if (
            snapshot != market.snapshot
            or Decimal(config.fee_fixed) != Decimal(market.profile.fixed_fee)
            or Decimal(config.fee_bps)
        ):
            raise ValueError("market rolling research must use the exact profile and fee identity")
        # Double side-specific costs independently as well as fixed fees/slippage.
        stress_execution = replace(
            market.execution,
            buy_fee_bps=market.execution.buy_fee_bps * 2,
            sell_fee_bps=market.execution.sell_fee_bps * 2,
        )
        stress_execution.validate(len(snapshot.bars))
    else:
        stress_execution = None

    def segment(start, stop):
        if market is None:
            return subset(snapshot, start, stop), None, None
        identity = digest(encoded({"full_identity": snapshot.sha256, "start": start, "stop": stop}))
        segment_snapshot = Snapshot(snapshot.bars[start:stop], identity, b"")
        policy = replace(market.execution, sessions=market.execution.sessions[start:stop])
        stress_policy = replace(stress_execution, sessions=stress_execution.sessions[start:stop])
        return segment_snapshot, policy, stress_policy

    if plan is None:
        plan = expanding_plan(len(snapshot.bars), min_train=min_train, test_size=test_size, gap=gap)
    _check_plan(len(snapshot.bars), plan, gap)
    folds = []
    paired = {"base": [], "double_cost": []}
    dates = []
    for fold in plan:
        train, train_policy, _ = segment(0, fold.train_end)
        test, test_policy, test_stress_policy = segment(fold.test_start, fold.test_end)
        # All tried variants are retained; only the training prefix can choose a candidate.
        training = {k: run(train, config, Strategy("trend", k), execution=train_policy)["metrics"] for k in LOOKBACKS}
        eligible = [k for k, m in training.items() if not m["risk_stopped"] and Decimal(m["net_return"]) >= 0]
        selected = min(
            eligible,
            key=lambda k: (-Decimal(training[k]["net_return"]), Decimal(training[k]["max_drawdown"]), k),
            default=None,
        )
        test_results = {}
        for regime, assumptions in (("base", config), ("double_cost", stressed)):
            candidates = {
                "baseline": Strategy("trend", BASELINE),
                "candidate": Strategy("trend", selected) if selected is not None else Strategy("cash"),
                "cash": Strategy("cash"),
                "hold": Strategy("hold"),
            }
            policy = test_policy if regime == "base" else test_stress_policy
            results = {
                name: run(test, assumptions, strategy, execution=policy) for name, strategy in candidates.items()
            }
            excess = _subtract(
                _returns(results["candidate"], assumptions.initial_cash),
                _returns(results["baseline"], assumptions.initial_cash),
            )
            paired[regime].extend(excess)
            test_results[regime] = {
                "metrics": {name: r["metrics"] for name, r in results.items()},
                "paired_excess_returns": excess,
            }
        folds.append(
            {
                **asdict(fold),
                "train_sha256": train.sha256,
                "test_sha256": test.sha256,
                "train_last": str(train.bars[-1].day),
                "test_first": str(test.bars[0].day),
                "test_last": str(test.bars[-1].day),
                "selected_lookback": selected,
                "training": {str(k): training[k] for k in LOOKBACKS},
                "test": test_results,
            }
        )
        dates.extend(str(b.day) for b in test.bars)

    # Descriptive paired summaries, not independent samples or significance declarations.
    summary = {}
    with localcontext() as ctx:
        ctx.prec = 40
        for regime, values in paired.items():
            present = [Decimal(x) for x in values if x is not None]
            summary[regime] = {
                "periods": len(values),
                "undefined": len(values) - len(present),
                "mean_paired_excess": str(sum(present, Decimal(0)) / len(present)) if present else None,
                "positive_folds": sum(
                    Decimal(f["test"][regime]["metrics"]["candidate"]["net_return"])
                    > Decimal(f["test"][regime]["metrics"]["baseline"]["net_return"])
                    for f in folds
                ),
                "candidate_risk_stops": sum(f["test"][regime]["metrics"]["candidate"]["risk_stopped"] for f in folds),
            }
    report = {
        "schema": "evoquant.walkforward/1",
        "engine_version": ENGINE_CONTRACT_VERSION,
        "data_sha256": snapshot.sha256,
        "source": source,
        "config": asdict(config),
        "stress_config": asdict(stressed),
        "purge_gap": gap,
        "plan": [asdict(f) for f in plan],
        "folds": folds,
        "dates": dates,
        "paired_excess_returns": paired,
        "summary": summary,
        "training_trials": len(folds) * len(LOOKBACKS),
        "test_backtests": len(folds) * 8,
        "unused_tail": len(snapshot.bars) - plan[-1].test_end,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Independent time partitions, not statistically independent or a market profitability claim. "
        "Each fold starts in cash and warms up only with its own test records. "
        "Search and rolling model decisions require separate multiplicity/uncertainty review.",
    }
    if market is not None:
        report.update(
            {
                "schema": "evoquant.market-walkforward/1",
                "market_profile": asdict(market.profile),
                "profile_sha256": market.profile_sha256,
                "market_data_sha256": market.data_sha256,
                "stress_side_fees": {
                    "buy_fee_bps": str(stress_execution.buy_fee_bps),
                    "sell_fee_bps": str(stress_execution.sell_fee_bps),
                },
            }
        )
    return report


def market_walkforward(
    data: MarketData,
    *,
    config: Config | None = None,
    plan: tuple[Fold, ...] | None = None,
    min_train: int = 100,
    test_size: int = 60,
    gap: int = 1,
) -> dict:
    if config is None:
        config = replace(Config(), fee_fixed=data.profile.fixed_fee, fee_bps="0")
    return walkforward(
        data.snapshot,
        config=config,
        plan=plan,
        min_train=min_train,
        test_size=test_size,
        gap=gap,
        source="market_profile",
        market=data,
    )


def verify_market_walkforward(data: MarketData, report: dict) -> bool:
    if report.get("data_sha256") != data.snapshot.sha256 or report.get("schema") != "evoquant.market-walkforward/1":
        return False
    return (
        market_walkforward(
            data,
            config=Config(**report["config"]),
            plan=tuple(Fold(**row) for row in report["plan"]),
            gap=report["purge_gap"],
        )
        == report
    )


def verify_walkforward(snapshot: Snapshot, report: dict) -> bool:
    if report.get("data_sha256") != snapshot.sha256 or report.get("schema") != "evoquant.walkforward/1":
        return False
    regenerated = walkforward(
        snapshot,
        config=Config(**report["config"]),
        plan=tuple(Fold(**row) for row in report["plan"]),
        gap=report["purge_gap"],
        source=report["source"],
    )
    return regenerated == report
