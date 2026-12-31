"""Training-only challenger selection followed by a single frozen comparison."""

from collections import defaultdict
from itertools import pairwise

from .financial_cognition import _number
from .financial_shadow import Moments, study
from .report import digest, encoded

NAMES = ("baseline", "direction", "magnitude", "joint")


def _keys(change):
    direction = "up" if change > 0 else "down" if change < 0 else "flat"
    size = "large" if abs(change) >= 100 else "small"
    return dict(zip(NAMES, ("all", direction, size, direction + "_" + size), strict=True))


def _score(rows):
    signals = [net for _, net in rows if net is not None]
    return {
        "count": len(rows),
        "brier": sum(loss for loss, _ in rows) / len(rows) if rows else None,
        "signals": len(signals),
        "double_cost_bps": sum(signals),
    }


def _fit(train, cost):
    groups = {name: defaultdict(Moments) for name in NAMES}
    history = {name: [] for name in NAMES}
    for previous, actual in pairwise(train):
        baseline = groups["baseline"]["all"]
        ready = baseline.count >= 8
        for name, key in _keys(previous).items():
            group = groups[name][key]
            if ready:
                prior = group if group.count >= 8 else baseline
                history[name].append(_prediction(prior, actual, cost))
        # Mature the label only after all forecasts have been scored.
        for name, key in _keys(previous).items():
            groups[name][key].observe(actual)
    metrics = {name: _score(rows) for name, rows in history.items()}
    ref = metrics["baseline"]
    candidates = [
        name
        for name in NAMES[1:]
        if ref["count"] >= 8
        and metrics[name]["brier"] < ref["brier"]
        and metrics[name]["double_cost_bps"] > max(0, ref["double_cost_bps"])
    ]
    winner = min(candidates, key=lambda name: metrics[name]["brier"], default=None)
    return {name: dict(values) for name, values in groups.items()}, metrics, winner


def _prediction(group, actual, cost):
    p = group.probability
    signal = p > 0.55 and group.total / group.count > 2 * cost
    return (p - int(actual > 0)) ** 2, actual - 2 * cost if signal else None


def arena(data):
    return _compare(data, study(data))


def _compare(data, shadow, *, prices=None):
    bars = data["bars"]
    split = data["train_size"]
    cost = shadow["estimated_cost_bps"]
    if prices is None:
        prices = [_number(row["close"], "0.00000001", 10**12) for row in bars]
    changes = [(b / a - 1) * 10000 for a, b in pairwise(prices)]
    groups, training, winner = _fit(changes[: split - 1], cost)
    frozen = {
        "model_version": "arena-v1",
        "scope": {k: shadow["request"][k] for k in ("market", "instrument", "horizon_minutes")},
        "source": shadow["source"],
        "dataset_kind": shadow["dataset_kind"],
        "estimated_cost_bps": cost,
        "training": training,
        "challenger": winner,
        "trained_through": bars[split - 1]["at"],
        "train_sha256": digest(encoded(bars[:split])),
        "parameters": {name: {k: vars(v) for k, v in g.items()} for name, g in groups.items()},
    }
    rows = {name: [] for name in NAMES}
    missing = dict.fromkeys(NAMES, 0)
    for previous, actual in pairwise(changes[split - 2 :]):
        for name, key in _keys(previous).items():
            group = groups[name].get(key)
            if group is None or group.count < 8:
                missing[name] += 1
                group = groups["baseline"]["all"]
            rows[name].append(_prediction(group, actual, cost))
    full = {name: _score(items) for name, items in rows.items()}
    recent = {name: _score(items[-8:]) for name, items in rows.items()}
    trials = {}
    for name in NAMES:
        reasons = []
        if name != "baseline":
            if missing[name]:
                reasons.append("insufficient_support")
            for label, metrics in (("holdout", full), ("recent", recent)):
                if metrics[name]["brier"] >= metrics["baseline"]["brier"]:
                    reasons.append(label + "_no_brier_gain")
                if metrics[name]["double_cost_bps"] <= max(0, metrics["baseline"]["double_cost_bps"]):
                    reasons.append(label + "_no_cost_gain")
        trials[name] = {"holdout": full[name], "recent": recent[name], "fallbacks": missing[name], "reasons": reasons}
    reasons = list(shadow["reasons"])
    reasons.extend(trials[winner]["reasons"] if winner else ["no_training_challenger"])
    result = {
        "schema": "evoquant.shadow-arena/1",
        "request": shadow["request"],
        "dataset_kind": shadow["dataset_kind"],
        "source": shadow["source"],
        "estimated_cost_bps": cost,
        "shadow_receipt": shadow["receipt_id"],
        "frozen": frozen,
        "freeze_id": digest(encoded(frozen)),
        "trials": trials,
        "trial_count": len(NAMES) - 1,
        "reasons": sorted(set(reasons)),
        "decision": "retain_baseline" if reasons else "review_only",
        "automatic_deployment": False,
        "execution_enabled": False,
        "model_calls": 0,
    }
    result["receipt_id"] = digest(encoded(result))
    return result
