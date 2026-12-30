"""Read-only benchmark-relative portfolio attribution from exact local replays.

Feature inspiration: Microsoft Qlib's documented portfolio and benchmark
analysis. This is EvoQuant-native arithmetic, not imported Qlib code/data.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .portfolio import _minor, _simulate, load_portfolio
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object, write_report

SCHEMA = "evoquant.portfolio-attribution/1"
ANNUAL_SESSIONS = 252
COMPONENTS = ("overnight_minor", "intraday_minor", "fee_impact_minor", "slippage_impact_minor")
AMOUNTS = (*COMPONENTS, "net_pnl_minor")


def _zero():
    return dict.fromkeys(AMOUNTS, 0)


def _sum_parts(rows):
    result = _zero()
    for row in rows:
        for key in AMOUNTS:
            result[key] += row[key]
    return result


def _subtract(a, b):
    return {k: a[k] - b[k] for k in AMOUNTS}


def _attribution(replay, assets, initial):
    """Independent exact integer-money bridge, day and asset; never alter a fill."""
    names = tuple(a.symbol for a in assets)
    dates = tuple(str(b.day) for b in assets[0].snapshot.bars)
    if len(replay["curve"]) != len(dates):
        raise ValueError("curve does not match local data coverage")
    by_day = defaultdict(list)
    known_dates, known_symbols = set(dates), set(names)
    for fill in replay["fills"]:
        if fill["date"] not in known_dates or fill["symbol"] not in known_symbols:
            raise ValueError("fill outside declared data")
        by_day[fill["date"]].append(fill)
    prior_positions = dict.fromkeys(names, 0)
    prior_close = None
    prior_equity = prior_cash = initial
    rows = []
    for i, (date, observed) in enumerate(zip(dates, replay["curve"], strict=True)):
        if observed["date"] != date or set(observed["positions"]) != set(names):
            raise ValueError("curve row/date does not match declared assets")
        # Prior end-of-day position earns only the overnight price movement;
        # intraday movement is earned by the post-open-fill position.
        opens = {a.symbol: _minor(a.snapshot.bars[i].open) for a in assets}
        closes = {a.symbol: _minor(a.snapshot.bars[i].close) for a in assets}
        pieces = {n: _zero() for n in names}
        positions = dict(prior_positions)
        cash = prior_cash
        for f in by_day[date]:
            n, qty, price, fee = f["symbol"], f["quantity"], f["price_minor"], f["fee_minor"]
            if any(type(x) is not int or x < 0 for x in (qty, price, fee)) or qty == 0 or price == 0:
                raise ValueError("invalid replay fill amount")
            side = f["side"]
            if side not in {"buy", "sell"}:
                raise ValueError("unknown replay fill side")
            sign = 1 if side == "buy" else -1
            slippage = sign * qty * (price - opens[n])
            if slippage < 0 or slippage != f["slippage_minor"]:
                raise ValueError("fill slippage differs from exact opening-price bridge")
            pieces[n]["fee_impact_minor"] -= fee
            pieces[n]["slippage_impact_minor"] -= slippage
            cash -= sign * qty * price + fee
            positions[n] += sign * qty
            if cash != f["cash_after_minor"] or positions[n] != f["position_after"] or cash < 0 or positions[n] < 0:
                raise ValueError("fill ledger differs from independent attribution bridge")
        if positions != observed["positions"] or cash != observed["cash_minor"]:
            raise ValueError("close cash/position bridge does not reconcile")
        for n in names:
            part = pieces[n]
            part["overnight_minor"] = prior_positions[n] * (opens[n] - prior_close[n]) if prior_close else 0
            part["intraday_minor"] = positions[n] * (closes[n] - opens[n])
            part["net_pnl_minor"] = sum(part[k] for k in COMPONENTS)
        totals = _sum_parts(pieces.values())
        equity = cash + sum(positions[n] * closes[n] for n in names)
        if equity != observed["equity_minor"] or totals["net_pnl_minor"] != equity - prior_equity:
            raise ValueError("daily exact minor-unit attribution does not reconcile")
        rows.append({"date": date, "equity_minor": equity, "components": totals, "assets": pieces})
        prior_positions, prior_close, prior_cash, prior_equity = positions, closes, cash, equity
    totals = _sum_parts(r["components"] for r in rows)
    metrics = replay["metrics"]
    if (
        totals["net_pnl_minor"] != prior_equity - initial
        or prior_equity != metrics["end_equity_minor"]
        or -totals["fee_impact_minor"] != metrics["fees_minor"]
        or -totals["slippage_impact_minor"] != metrics["slippage_minor"]
    ):
        raise ValueError("total exact minor-unit attribution does not reconcile")
    return {
        "daily": rows,
        "totals": totals,
        "by_asset": {n: _sum_parts(r["assets"][n] for r in rows) for n in names},
        "curve_sha256": digest(encoded(replay["curve"])),
        "fill_sha256": digest(encoded(replay["fills"])),
        "metrics": metrics,
    }


def _drawdown(values, dates, initial):
    """Close-only drawdown, counting observed sessions rather than elapsed dates."""
    peak = initial
    peak_date = None  # Starting capital, before first observation.
    worst = D(0)
    witness = None
    underwater = longest = 0
    for i, (value, date) in enumerate(zip(values, dates, strict=True)):
        if value >= peak:
            peak, peak_date = value, date
            underwater = 0
        else:
            underwater += 1
            longest = max(longest, underwater)
            if peak <= 0:
                raise ValueError("invalid drawdown peak")
            depth = (peak - value) / peak
            if depth > worst:
                worst = depth
                # Later recovery is the first return to this peak level,
                # including equality; no forced recovery at the last date.
                recovery = next((j for j in range(i + 1, len(values)) if values[j] >= peak), None)
                witness = {
                    "peak_date": peak_date,
                    "trough_date": date,
                    "recovery_date": dates[recovery] if recovery is not None else None,
                    "sessions_trough_to_recovery": recovery - i if recovery is not None else None,
                }
    return {
        "maximum_drawdown": str(worst),
        "longest_underwater_observed_sessions": longest,
        "current_underwater_observed_sessions": underwater,
        "maximum_drawdown_window": witness,
    }


def _return(value, previous):
    return D(value) / previous - 1 if previous > 0 else None


def _text(value):
    return None if value is None else str(value)


def _risk(strategy, benchmark, initial):
    dates = [r["date"] for r in strategy]
    left = [r["equity_minor"] for r in strategy]
    right = [r["equity_minor"] for r in benchmark]
    l0 = r0 = initial
    active = []
    curve = []
    for day, l1, r1 in zip(dates, left, right, strict=True):
        a, b = _return(l1, l0), _return(r1, r0)
        delta = a - b if a is not None and b is not None else None
        if delta is not None:
            active.append(delta)
        curve.append(
            {
                "date": day,
                "strategy_return": _text(a),
                "benchmark_return": _text(b),
                "active_daily_return_difference": _text(delta),
                "cumulative_return_difference": str(D(l1 - r1) / initial),
                "relative_wealth_minus_one": _text(_return(l1, r1)),
            }
        )
        l0, r0 = l1, r1
    defined = len(active) == len(dates) and len(active) >= 2
    avg = sum(active, D(0)) / len(active) if defined else None
    std = (
        (D(0) if len(set(active)) == 1 else (sum((x - avg) ** 2 for x in active) / (len(active) - 1)).sqrt())
        if defined
        else None
    )
    annual = D(ANNUAL_SESSIONS).sqrt()
    return {
        "active_return_observations": len(active),
        "annualization_assumption_sessions": ANNUAL_SESSIONS,
        "daily_active_return_mean": _text(avg),
        "annualized_tracking_error": _text(std * annual if std is not None else None),
        "annualized_information_ratio": _text(avg / std * annual if std is not None and std > 0 else None),
        "information_ratio_status": "defined_descriptive"
        if std is not None and std > 0
        else "undefined_zero_variance"
        if std == 0
        else "undefined_incomplete_return_series",
        "strategy_drawdown": _drawdown([D(v) for v in left], dates, D(initial)),
        "benchmark_drawdown": _drawdown([D(v) for v in right], dates, D(initial)),
        "relative_wealth_drawdown": _drawdown([D(a) / b for a, b in zip(left, right, strict=True)], dates, D(1))
        if all(v > 0 for v in right)
        else None,
        "curve": curve,
    }


def _compare(strategy, benchmark, initial):
    a, b = strategy["daily"], benchmark["daily"]
    if not a or [r["date"] for r in a] != [r["date"] for r in b]:
        raise ValueError("benchmark must cover identical ordered observations")
    names = tuple(strategy["by_asset"])
    if set(names) != set(benchmark["by_asset"]):
        raise ValueError("benchmark must cover identical asset universe")
    months = defaultdict(list)
    daily = []
    for x, y in zip(a, b, strict=True):
        parts = {n: _subtract(x["assets"][n], y["assets"][n]) for n in names}
        delta = _subtract(x["components"], y["components"])
        if delta != _sum_parts(parts.values()):
            raise ValueError("active attribution does not sum across assets")
        row = {
            "date": x["date"],
            "strategy_equity_minor": x["equity_minor"],
            "benchmark_equity_minor": y["equity_minor"],
            "strategy_components_minor": x["components"],
            "benchmark_components_minor": y["components"],
            "excess_components_minor": delta,
            "excess_assets_minor": parts,
        }
        months[row["date"][:7]].append(row)
        daily.append(row)
    excess = _sum_parts(r["excess_components_minor"] for r in daily)
    if excess["net_pnl_minor"] != a[-1]["equity_minor"] - b[-1]["equity_minor"]:
        raise ValueError("terminal active attribution differs from paired equity difference")
    monthly = []
    start_a = start_b = initial
    for month, rows in months.items():
        last = rows[-1]
        end_a, end_b = last["strategy_equity_minor"], last["benchmark_equity_minor"]
        ret_a, ret_b = _return(end_a, start_a), _return(end_b, start_b)
        monthly.append(
            {
                "month": month,
                "observed_sessions": len(rows),
                "first": rows[0]["date"],
                "last": last["date"],
                "strategy_return": _text(ret_a),
                "benchmark_return": _text(ret_b),
                "period_return_difference": _text(ret_a - ret_b if ret_a is not None and ret_b is not None else None),
                "strategy_components_minor": _sum_parts(r["strategy_components_minor"] for r in rows),
                "benchmark_components_minor": _sum_parts(r["benchmark_components_minor"] for r in rows),
                "excess_components_minor": _sum_parts(r["excess_components_minor"] for r in rows),
                "excess_assets_minor": {n: _sum_parts(r["excess_assets_minor"][n] for r in rows) for n in names},
            }
        )
        start_a, start_b = end_a, end_b
    if _sum_parts(r["excess_components_minor"] for r in monthly) != excess:
        raise ValueError("monthly attribution does not reconcile")
    return {
        "strategy_totals_minor": strategy["totals"],
        "benchmark_totals_minor": benchmark["totals"],
        "excess_totals_minor": excess,
        "strategy_by_asset_minor": strategy["by_asset"],
        "benchmark_by_asset_minor": benchmark["by_asset"],
        "excess_by_asset_minor": {n: _subtract(strategy["by_asset"][n], benchmark["by_asset"][n]) for n in names},
        "end_return_difference": str(D(excess["net_pnl_minor"]) / initial),
        "relative_wealth_minus_one": _text(_return(a[-1]["equity_minor"], b[-1]["equity_minor"])),
        "replay_bindings": {
            k: {field: value[field] for field in ("curve_sha256", "fill_sha256", "metrics")}
            for k, value in (("strategy", strategy), ("benchmark", benchmark))
        },
        "risk": _risk(a, b, initial),
        "monthly": monthly,
        "daily": daily,
    }


def audit(manifest: Path):
    """Replay both base and double-cost equal-universe, equal-risk benchmark pairs."""
    m, assets, config, cap = load_portfolio(manifest)
    initial = _minor(config["initial_cash"])
    with localcontext() as ctx:
        ctx.prec = 40
        pairs = {}
        for label, stress in (("base", False), ("double_cost", True)):
            strategy = _attribution(_simulate(m, assets, config, cap, stress=stress), assets, initial)
            benchmark = _attribution(_simulate(m, assets, config, cap, stress=stress, benchmark=True), assets, initial)
            pairs[label] = _compare(strategy, benchmark, initial)
    report = {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(m)),
        "currency": m["currency"],
        "initial_minor": initial,
        "assets": [a.symbol for a in assets],
        "pairs": pairs,
        "benchmark": "same declared assets, equal-hold allocation, same risk gates, rebalance and matched costs",
        "model_calls": 0,
        "automatic_promotion": False,
        "automatic_deployment": False,
        "warning": "Exact replay attribution of historical simulated holdings/fees, not factor causality or a no-cost counterfactual. Base and double-cost runs have different fills. The benchmark is not an index. Monthly bins may be partial; descriptive arithmetic active-return IR uses 252-session annualization, not inference. No live market certification or trading advice.",
    }
    report["attribution_sha256"] = digest(encoded(report))
    return report


def verify(manifest, report):
    try:
        return encoded(audit(manifest)) == encoded(report)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path)
    group.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.verify:
            if not verify(args.manifest, read_object(args.verify, REPORT_LIMIT)):
                raise ValueError("portfolio attribution report differs on recomputation")
            print("verified")
        else:
            write_report(args.out, audit(args.manifest))
            print(args.out)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
