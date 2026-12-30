"""Read-only close-mark shock scenarios on independently replayed portfolio positions."""

from __future__ import annotations

import argparse
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .portfolio import _floor, _identifier, _minor, _ratio, _simulate, load_portfolio
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object, write_report

INPUT = "evoquant.portfolio-shock-input/1"
REPORT = "evoquant.portfolio-shock/1"
VARIANTS = (
    ("base", False, False),
    ("double_cost", True, False),
    ("equal_hold_benchmark", False, True),
    ("equal_hold_double_cost", True, True),
)


def _scenarios(plan, manifest, assets):
    if (
        type(plan) is not dict
        or set(plan) != {"schema", "portfolio_manifest_sha256", "scenarios"}
        or plan["schema"] != INPUT
    ):
        raise ValueError("unsupported shock plan")
    if plan["portfolio_manifest_sha256"] != digest(encoded(manifest)):
        raise ValueError("shock plan must bind the exact portfolio manifest")
    scenarios = plan["scenarios"]
    if type(scenarios) is not list or not 1 <= len(scenarios) <= 8:
        raise ValueError("declare one to eight fixed scenarios")
    names = {a.symbol for a in assets}
    seen, result = set(), []
    for spec in scenarios:
        if type(spec) is not dict or set(spec) != {"id", "haircuts", "loss_limit", "drawdown_limit"}:
            raise ValueError("invalid scenario specification")
        ident = _identifier(spec["id"])
        if ident in seen or type(spec["haircuts"]) is not dict or set(spec["haircuts"]) != names:
            raise ValueError("unique scenario IDs and explicit haircuts for all assets required")
        seen.add(ident)
        discounts = {k: _ratio(v) for k, v in spec["haircuts"].items()}
        loss_limit, drawdown_limit = _ratio(spec["loss_limit"]), _ratio(spec["drawdown_limit"])
        if loss_limit <= 0 or drawdown_limit <= 0:
            raise ValueError("positive scenario risk limits required")
        result.append((ident, discounts, loss_limit, drawdown_limit))
    return sorted(result, key=lambda x: x[0])


def _shock_day(row, marks, discounts, peak, gross_cap, asset_cap):
    """Value the frozen long-only holding vector without executing any orders."""
    positions, cash, equity = row["positions"], row["cash_minor"], row["equity_minor"]
    if set(positions) != set(marks) or set(discounts) != set(marks):
        raise ValueError("holding and mark symbol set differs")
    if type(cash) is not int or cash < 0 or type(equity) is not int or equity < 0 or peak <= 0:
        raise ValueError("invalid replayed equity or cash")
    if any(type(q) is not int or q < 0 for q in positions.values()):
        raise ValueError("invalid replayed holding quantity")
    values = {k: positions[k] * marks[k] for k in sorted(marks)}
    if equity != cash + sum(values.values()):
        raise ValueError("baseline mark-to-market failed reconciliation")
    shocked = {k: _floor(D(v) * (1 - discounts[k])) for k, v in values.items()}
    total = cash + sum(shocked.values())
    loss = D(equity - total) / equity if equity else None
    drawdown = max(D(0), D(peak - total) / peak)
    gross = D(sum(shocked.values())) / total if total else None
    single = max(D(v) / total for v in shocked.values()) if total else None
    return {
        "date": row["date"],
        "baseline_cash_minor": cash,
        "baseline_equity_minor": equity,
        "baseline_peak_minor": peak,
        "shocked_equity_minor": total,
        "positions": positions,
        "baseline_values_minor": values,
        "shocked_values_minor": shocked,
        "immediate_loss": str(loss) if loss is not None else None,
        "drawdown_from_unshocked_high_water": str(drawdown),
        "stressed_gross": str(gross) if gross is not None else None,
        "stressed_max_asset_weight": str(single) if single is not None else None,
        "stressed_cap_breach": bool(gross is None or single is None or gross > gross_cap or single > asset_cap),
    }


def _summarize(curve, assets, discounts, loss_limit, drawdown_limit, c, cap):
    if len(curve) != len(assets[0].snapshot.bars):
        raise ValueError("portfolio curve differs from declared date coverage")
    # The unshocked high water includes initial cash; shocks are independent snapshot scenarios,
    # never compounded down the curve or used to change historical strategy positions.
    peak = _minor(c["initial_cash"])
    loss_worst = drawdown_worst = None
    exposed = loss_breaches = drawdown_breaches = cap_breaches = no_equity = 0
    for i, row in enumerate(curve):
        if row["date"] != str(assets[0].snapshot.bars[i].day):
            raise ValueError("portfolio curve date differs from frozen data")
        marks = {a.symbol: _minor(a.snapshot.bars[i].close) for a in assets}
        peak = max(peak, row["equity_minor"])
        stress = _shock_day(row, marks, discounts, peak, c["max_allocation"], cap)
        exposed += bool(sum(row["positions"].values()))
        if stress["immediate_loss"] is None:
            no_equity += 1
        else:
            loss = D(stress["immediate_loss"])
            if loss_worst is None or loss > D(loss_worst["immediate_loss"]):
                loss_worst = stress
            loss_breaches += loss >= loss_limit
        dd = D(stress["drawdown_from_unshocked_high_water"])
        if drawdown_worst is None or dd > D(drawdown_worst["drawdown_from_unshocked_high_water"]):
            drawdown_worst = stress
        drawdown_breaches += dd >= drawdown_limit
        cap_breaches += stress["stressed_cap_breach"]
    status = (
        "stress_limit_breached"
        if any((loss_breaches, drawdown_breaches, cap_breaches, no_equity))
        else "no_exposure"
        if not exposed
        else "no_declared_snapshot_breach"
    )
    return {
        "status": status,
        "session_count": len(curve),
        "exposed_sessions": exposed,
        "loss_limit_breach_sessions": loss_breaches,
        "drawdown_limit_breach_sessions": drawdown_breaches,
        "stressed_cap_breach_sessions": cap_breaches,
        "undefined_equity_sessions": no_equity,
        "worst_loss_witness": loss_worst,
        "worst_drawdown_witness": drawdown_worst,
    }


def default_plan(manifest: Path):
    m, assets, _, _ = load_portfolio(manifest)
    # Fixed illustrative stress scenarios, not calibrated or predicted market shocks.
    return {
        "schema": INPUT,
        "portfolio_manifest_sha256": digest(encoded(m)),
        "scenarios": [
            {
                "id": "all-down-10",
                "haircuts": {a.symbol: "0.10" for a in assets},
                "loss_limit": "0.10",
                "drawdown_limit": m["config"]["max_drawdown"],
            },
            {
                "id": "all-down-25",
                "haircuts": {a.symbol: "0.25" for a in assets},
                "loss_limit": "0.10",
                "drawdown_limit": m["config"]["max_drawdown"],
            },
        ],
    }


def audit(manifest: Path, plan: dict):
    m, assets, c, cap = load_portfolio(manifest)
    scenarios = _scenarios(plan, m, assets)
    with localcontext() as ctx:
        ctx.prec = 40
        results = {}
        for name, cost, benchmark in VARIANTS:
            replay = _simulate(m, assets, c, cap, stress=cost, benchmark=benchmark)
            results[name] = {
                "baseline_curve_sha256": digest(encoded(replay["curve"])),
                "baseline_metrics": replay["metrics"],
                "scenarios": {
                    ident: _summarize(replay["curve"], assets, shocks, loss_limit, dd_limit, c, cap)
                    for ident, shocks, loss_limit, dd_limit in scenarios
                },
            }
    return {
        "schema": REPORT,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(m)),
        "plan_sha256": digest(encoded(plan)),
        "currency": m["currency"],
        "session": str(assets[0].snapshot.bars[-1].day),
        "scenarios": plan["scenarios"],
        "results": results,
        "model_calls": 0,
        "automatic_promotion": False,
        "automatic_deployment": False,
        "liquidity_or_execution_verified": False,
        "warning": "Declared independent mark shocks of historical generic same-currency portfolio positions; "
        "not compounded, no trades, liquidity, FX, exchange rules, forecast, probability, or future loss proof.",
    }


def verify(manifest, plan, report):
    try:
        return encoded(audit(manifest, plan)) == encoded(report)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    out = parser.add_mutually_exclusive_group(required=True)
    out.add_argument("--out", type=Path)
    out.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        plan = read_object(args.plan)
        if args.verify:
            if not verify(args.manifest, plan, read_object(args.verify, REPORT_LIMIT)):
                raise ValueError("portfolio shock report differs on recomputation")
            print("VERIFIED")
        else:
            write_report(args.out, audit(args.manifest, plan))
            print("AUDITED")
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
