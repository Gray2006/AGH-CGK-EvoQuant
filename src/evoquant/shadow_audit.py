"""Batch cross-check of the incremental shadow engine, independent of its state."""

from functools import reduce
from itertools import pairwise
from math import isclose
from operator import add

from .financial_cognition import _number


def audit(bars, split, cost, holdout, forecast):
    prices = [_number(row["close"], "0.00000001", 10**12) for row in bars]
    returns = [(b / a - 1) * 10000 for a, b in pairwise(prices)]

    def state(r):
        return "flat" if r == 0 else "up" if r > 0 else "down"

    train = returns[: split - 1]
    outcomes = {"up": [], "down": [], "flat": []}
    for before, after in pairwise(train):
        outcomes[state(before)].append(after)
    base = (1 + sum(r > 0 for r in train[1:])) / (len(train) + 1)

    def estimate(previous):
        key = state(previous)
        sample = outcomes[key]
        n = len(sample)
        if n < 8:
            return None
        return {
            "state": key,
            "samples": n,
            "p_up": (1 + sum(x > 0 for x in sample)) / (n + 2),
            # Match the streaming accumulation order at the strict cost threshold.
            "mean_bps": reduce(add, sample, 0.0) / n,
        }

    fitted = {state(x): estimate(x) for x in (-1, 0, 1)}
    current = fitted[state(returns[-1])]
    if (current is None) != (forecast is None) or (
        current
        and (
            any(current[k] != forecast[k] for k in ("state", "samples", "p_up"))
            or not isclose(current["mean_bps"], forecast["mean_bps"], abs_tol=1e-9)
        )
    ):
        raise ValueError("shadow forecast mismatch")

    rows = []
    for i in range(split - 1, len(returns)):
        pred = fitted[state(returns[i - 1])]
        if pred is None:
            rows.append(None)
            continue
        p = pred["p_up"]
        r = returns[i]
        signal = p > 0.55 and pred["mean_bps"] > 2 * cost
        rows.append((p, int(r > 0), r if signal else None))

    def summarize(window):
        valid = [row for row in window if row is not None]
        n = len(valid)
        signals = [r for _, _, r in valid if r is not None]
        return {
            "count": len(window),
            "scored": n,
            "signals": len(signals),
            "brier": sum((p - y) ** 2 for p, y, _ in valid) / n if n else None,
            "baseline_brier": sum((base - y) ** 2 for _, y, _ in valid) / n if n else None,
            "sum_net_bps": sum(r - cost for r in signals),
            "sum_double_cost_bps": sum(r - 2 * cost for r in signals),
        }

    for key, expected in summarize(rows).items():
        actual = holdout[key]
        if actual != expected and (None in (actual, expected) or not isclose(actual, expected, abs_tol=1e-8)):
            raise ValueError(f"shadow holdout mismatch: {key}")

    bins = []
    for index in range(5):
        group = [(row[0], row[1]) for row in rows if row and int(row[0] * 5) == index]
        n = len(group)
        bins.append(
            {
                "lower": index / 5,
                "count": n,
                "mean_prediction": sum(p for p, _ in group) / n if n else None,
                "observed_up": sum(y for _, y in group) / n if n else None,
            }
        )
    recent = summarize(rows[-8:])
    reasons = []
    if recent["scored"] < 8:
        reasons.append("recent_incomplete")
    elif recent["brier"] >= recent["baseline_brier"]:
        reasons.append("recent_brier_degradation")
    if recent["signals"] and recent["sum_double_cost_bps"] <= 0:
        reasons.append("recent_stressed_loss")
    return {
        "recent": recent,
        "from": bars[-8]["at"],
        "through": bars[-1]["at"],
        "status": "paused" if reasons else "observing",
        "reasons": reasons,
        "reliability": bins,
    }
