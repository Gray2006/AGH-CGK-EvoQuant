"""Bounded, training-only shadow experiments and chronological fallback rehearsal."""

from collections import defaultdict
from fractions import Fraction
from itertools import pairwise
from math import exp, log1p

from .financial_cognition import _number
from .financial_shadow import Moments, _context, _price
from .independent_validation import holm_adjust
from .report import digest, encoded
from .shadow_arena import NAMES, _keys, _prediction, _score


def _conditional_p(reference, candidate):
    # Under E[baseline loss - candidate loss | past] <= 0 the product
    # of (1 + gain) is a nonnegative supermartingale starting at one.
    log_e = 0.0
    peak = 0.0
    for (base, _), (loss, _) in zip(reference, candidate, strict=True):
        gain = base - loss
        if gain <= -1:
            break
        log_e += log1p(gain)
        peak = max(peak, log_e)
    return Fraction(max(1e-15, exp(-peak)))


def _rehearse(rows, winner, times):
    base = rows["baseline"]
    active = winner or "baseline"
    realized = []
    rollback = None
    for i, at in enumerate(times):
        realized.append(rows[active][i])
        if active == "baseline" or i < 7:
            continue
        recent = _score(realized[-8:])
        ref = _score(base[i - 7 : i + 1])
        reasons = []
        if recent["brier"] >= ref["brier"]:
            reasons.append("no_recent_probability_gain")
        if recent["double_cost_bps"] <= max(0, ref["double_cost_bps"]):
            reasons.append("no_recent_stressed_gain")
        if reasons:
            rollback = {
                "at": at,
                "from": active,
                "to": "baseline",
                "reasons": reasons,
                "window": recent,
                "reference": ref,
                "remaining": len(times) - i - 1,
            }
            active = "baseline"
    return {
        "initial": winner or "baseline",
        "final": active,
        "rollback": rollback,
        "realized": _score(realized),
        "baseline": _score(base),
        "without_rollback": _score(rows[winner or "baseline"]),
    }


def explore(data, budget=3):
    if type(budget) is not int or not 0 <= budget <= 3:
        raise ValueError("budget must be an integer from 0 to 3")
    return _explore(data, budget, _context(data))


def _explore(data, budget, context, *, prices=None):
    shadow, source, series, size, cutoff, step = context
    bars = series[:size]
    cost = _number(data["cognition"]["risk"]["estimated_cost_bps"], 0, 10000)
    if prices is None:
        prices = [_price(row, cutoff - step * (len(series) - 1 - i)) for i, row in enumerate(bars)]
    changes = [(b / a - 1) * 10000 for a, b in pairwise(prices)]
    if any(abs(change) > 10000 for change in changes):
        raise ValueError("return outside expert range")
    split = len(bars) // 2
    stop = len(bars) * 3 // 4
    names = NAMES[: budget + 1]
    groups = {name: defaultdict(Moments) for name in names}
    for prev, actual in pairwise(changes[: split - 1]):
        keys = _keys(prev)
        for name in names:
            groups[name][keys[name]].observe(actual)
    base = groups["baseline"]["all"]
    rows = {name: [] for name in names}
    missing = dict.fromkeys(names, 0)
    enough = base.count >= 8 and min(stop - split, len(bars) - stop) >= 8
    if enough:
        for i in range(split, len(bars)):
            keys = _keys(changes[i - 2])
            for name in names:
                group = groups[name].get(keys[name])
                if group is None or group.count < 8:
                    if i < stop:
                        missing[name] += 1
                    group = base
                rows[name].append(_prediction(group, changes[i - 1], cost))
    n = stop - split
    validation = {name: items[:n] for name, items in rows.items()}
    scores = {name: _score(items) for name, items in validation.items()}
    raw = {
        name: _conditional_p(validation["baseline"], validation[name]) if enough and name in names else None
        for name in NAMES[1:]
    }
    adjusted = holm_adjust(raw)
    tasks = []
    eligible = []
    for name in NAMES[1:]:
        reasons = []
        if name not in names:
            reasons.append("budget_exhausted")
        elif not enough:
            reasons.append("need_more_training")
        else:
            if missing[name]:
                reasons.append("sparse_state")
            if adjusted[name] > Fraction(1, 20) or scores[name]["brier"] >= scores["baseline"]["brier"]:
                reasons.append("insufficient_probability_evidence")
            if scores[name]["double_cost_bps"] <= max(0, scores["baseline"]["double_cost_bps"]):
                reasons.append("insufficient_stressed_gain")
            if not reasons:
                eligible.append(name)
        tasks.append(
            {
                "expert": name,
                "status": "deferred" if raw[name] is None else "rejected" if reasons else "eligible",
                "reasons": reasons,
                "validation": scores.get(name) if raw[name] is not None else None,
                "conditional_p": float(raw[name]) if raw[name] is not None else None,
                "holm_p": float(adjusted[name]) if adjusted[name] is not None else None,
            }
        )
    winner = min(eligible, key=lambda k: scores[k]["brier"], default=None)
    rehearsal = (
        _rehearse({k: v[n:] for k, v in rows.items()}, winner, [b["at"] for b in bars[stop:]]) if enough else None
    )
    result = {
        "schema": "evoquant.shadow-lab/1",
        "source": source,
        "dataset_kind": shadow["dataset_kind"],
        "scope": {k: shadow["request"][k] for k in ("market", "instrument", "horizon_minutes")},
        "training_sha256": digest(encoded(bars)),
        "estimated_cost_bps": cost,
        "fit_through": bars[split - 1]["at"],
        "selection_through": bars[stop - 1]["at"],
        "trained_through": bars[-1]["at"],
        "budget": budget,
        "tested": sum(p is not None for p in raw.values()),
        "research_tasks": tasks,
        "baseline": scores["baseline"],
        "rehearsal": rehearsal,
        "execution_enabled": False,
        "automatic_deployment": False,
        "model_calls": 0,
    }
    result["receipt_id"] = digest(encoded(result))
    return result
