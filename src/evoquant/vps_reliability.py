"""Versioned stricter VPS assessment. Older reports replay under their original policies."""

from __future__ import annotations

import math

from .vps_reference.research import MAX_PRIOR_SHARE, digest
from .vps_reference.window_validation import multiwindow

SCHEMA = "vps.spot-window-report/3"
POLICY = {
    "maximum_drawdown_fraction": 0.10,
    "minimum_fills_per_window_per_cost_scenario": 2,
    "comparison": "strictly positive excess return over cost-matched equal-weight and cash",
    "stability": "every holdout independently passes all axes; no ensemble or pooling",
}


def strict_volume(history):
    """Reject the entire snapshot on zero-volume candles, before running outcomes.

    No open fill is made conditional on the as-yet-unseen full day's volume.
    Existing exact reference replay remains unchanged for legacy verification.
    """
    for symbol, rows in history.items():
        for row in rows:
            vol = row["v"]
            if isinstance(vol, bool) or not math.isfinite(float(vol)) or float(vol) <= 0:
                raise ValueError(f"{symbol} at {row.get('t')}: positive candle volume required")


def assess(report):
    """Separate evidence axes; the winner has not been selected on holdout outcomes."""
    threshold = POLICY["maximum_drawdown_fraction"]
    min_fills = POLICY["minimum_fills_per_window_per_cost_scenario"]
    panes = []
    for h in report["holdouts"]:
        strategy = h["strategy"]
        base_cmp = h["comparators"]["equal_weight_base"]["total_return"]
        stress_cmp = h["comparators"]["equal_weight_stress"]["total_return"]
        axes = {
            "base_profit": None,
            "stress_profit": None,
            "base_excess_equal_weight": None,
            "stress_excess_equal_weight": None,
            "drawdown_within_cap": None,
            "sufficient_fills": None,
        }
        base_excess = stress_excess = None
        if strategy is not None:
            base, stress = strategy["base"], strategy["stress"]
            base_excess = base["total_return"] - base_cmp
            stress_excess = stress["total_return"] - stress_cmp
            axes = {
                "base_profit": base["total_return"] > 0,
                "stress_profit": stress["total_return"] > 0,
                "base_excess_equal_weight": base_excess > 0,
                "stress_excess_equal_weight": stress_excess > 0,
                "drawdown_within_cap": min(base["max_dd"], stress["max_dd"]) >= -threshold,
                "sufficient_fills": min(base["n_fills"], stress["n_fills"]) >= min_fills,
            }
        if report.get("schema") == SCHEMA:
            axes["within_liquidity"] = (all(not any(x["liquidity"]["blocked"].values()) for x in strategy.values())
                                        if strategy else None)
        panes.append(
            {
                "start_ms": h["start_ms"],
                "end_ms": h["end_ms"],
                "base_excess_over_equal_weight": base_excess,
                "stress_excess_over_equal_weight": stress_excess,
                "axes": axes,
                "all_axes_pass": all(v is True for v in axes.values()),
            }
        )
    aggregate = {
        axis: all(p["axes"][axis] is True for p in panes) if report["frozen_winner"] is not None else None
        for axis in panes[0]["axes"]
    }
    evaluated = report["frozen_winner"] is not None
    stable = all(p["all_axes_pass"] for p in panes) if evaluated else None
    return {
        "policy": dict(POLICY),
        "status": "local_axes_pass" if stable else ("local_axes_failed" if evaluated else "abstained"),
        "axes": aggregate,
        "evaluated_windows": len(panes) if evaluated else 0,
        "passing_windows": sum(p["all_axes_pass"] for p in panes),
        "stable_all_windows": stable,
        "windows": panes,
        "eligible_for_automatic_adoption": False,
        "learning_success_verified": False,
        "interpretation": "local retrospective evidence only; positive returns alone do not establish learning",
    }


def multiwindow_strict(history, plan, *, capped=True):
    strict_volume(history)
    reference = multiwindow(history, plan, cap_prior_volume=capped)
    reference["schema"] = SCHEMA if capped else "vps.spot-window-report/2"
    if capped:
        reference["liquidity_policy"] = {
            "max_prior_volume_share": MAX_PRIOR_SHARE, "unit": "base asset",
            "overflow": "reject entire strategy order; no automatic carry",
            "benchmark": "uncapped theoretical equal weight",
            "blocked_training_candidates": sum(bool(r["blocked_orders"]) for r in reference["training_candidates"]),
        }
    reference["assessment"] = assess(reference)
    reference["input_policy"] = "reject every zero-volume candle before replay; no open use of future daily volume"
    del reference["report_sha256"]
    reference["report_sha256"] = digest(reference)
    return reference
