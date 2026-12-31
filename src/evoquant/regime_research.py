"""Offline state-conditional expert comparison with delayed paper fills."""

from collections import Counter, defaultdict
from math import exp, isfinite, log, sqrt
from statistics import quantiles

from .report import digest, encoded
from .shadow_lab import _conditional_p

STATES = ("rising", "falling", "range", "volatile")
EXPERTS = ("short_move", "trend", "variability")


def _features(prices, i):
    moves = [log(prices[j] / prices[j - 1]) for j in range(i - 19, i + 1)]
    rms = sqrt(sum(v * v for v in moves) / 20)
    strength = sum(moves) / (sqrt(20) * rms) if rms else 0.0
    return rms, strength, moves[-1]


def _classify(feature, cut):
    rms, strength, last = feature
    trend = "up" if strength >= 1 else "down" if strength <= -1 else "flat"
    variability = "high" if rms > cut else "normal"
    state = "volatile" if variability == "high" else {"up": "rising", "down": "falling", "flat": "range"}[trend]
    return state, {
        "short_move": "up" if last > 0 else "down" if last < 0 else "flat",
        "trend": trend,
        "variability": variability,
    }


def _walk(prices, features, origin, h, cost):
    fit = 3 * origin // 5
    freeze = 4 * origin // 5
    cut = quantiles([f[0] for f in features[20:fit]], n=4, method="inclusive")[2]
    keys = [_classify(f, cut) if f is not None else None for f in features]
    groups = defaultdict(Counter)

    # Enter at next observation, exit h observations after entry.
    def outcome(i):
        return prices[i + h + 1] / prices[i + 1] - 1

    for i in range(20, fit - h - 1):
        up = int(outcome(i) > 0)
        groups["base"][up] += 1
        for name, key in keys[i][1].items():
            groups[name, key][up] += 1
    base = (groups["base"][1] + 1) / (groups["base"].total() + 2)

    def experts(i):
        return {
            name: (groups[name, key][1] + 8 * base) / (groups[name, key].total() + 8)
            for name, key in keys[i][1].items()
        }

    losses = {s: Counter() for s in STATES}
    support = Counter()
    for i in range(fit, freeze - h - 1, h + 1):
        state = keys[i][0]
        support[state] += 1
        y = int(outcome(i) > 0)
        for name, p in experts(i).items():
            losses[state][name] += (p - y) ** 2
    weights = {}
    for state in STATES:
        n = support[state]
        values = {name: exp(-8 * losses[state][name] / n) if n >= 8 else 1 for name in EXPERTS}
        weights[state] = {key: v / sum(values.values()) for key, v in values.items()}

    def forecast(i):
        state = keys[i][0]
        if support[state] < 8:
            return base
        return sum(weights[state][name] * p for name, p in experts(i).items())

    def gate(i):
        if support[keys[i][0]] < 8:
            return "sparse", None
        value = forecast(i)
        if value <= 0.55:
            return "below_floor", value
        if value <= base:
            return "below_reference", value
        return "signal", value

    # The fixed grid remains the only decision path. Other grids only
    # count eligible observations, without looking up realised returns.
    offsets = []
    for shift in range(h + 1):
        totals = dict.fromkeys(("sparse", "below_floor", "below_reference", "signal"), 0)
        maximum = None
        for i in range(freeze + shift, len(prices) - h - 1, h + 1):
            reason, value = gate(i)
            totals[reason] += 1
            if value is not None and (maximum is None or value > maximum):
                maximum = value
        offsets.append({"offset": shift, "count": sum(totals.values()), **totals, "max_supported": maximum})
    results = {s: Counter() for s in STATES}
    cash = [1.0, 1.0]
    peaks = [1.0, 1.0]
    drawdown = [0.0, 0.0]
    trades = 0
    last_exit = freeze + 1
    sample = []
    reference, candidate = [], []
    for i in range(freeze, len(prices) - h - 1, h + 1):
        last_exit = i + h + 1
        state = keys[i][0]
        score = results[state]
        reason, estimate = gate(i)
        p = base if estimate is None else estimate
        r = outcome(i)
        y = int(r > 0)
        score["count"] += 1
        score["loss"] += (p - y) ** 2
        reference.append(((base - y) ** 2, None))
        candidate.append(((p - y) ** 2, None))
        score["reference"] += (base - y) ** 2
        if reason != "signal":
            continue
        if len(sample) < 5:
            sample.append({"signal": i, "entry": i + 1, "exit": last_exit, "p": p, "return": r, "state": state})
        trades += 1
        score["signals"] += 1
        for j in range(2):
            cash[j] *= max(0.0, 1 + r - (j + 1) * cost / 10000)
            if not isfinite(cash[j]):
                raise ValueError("simulation value overflow")
            peaks[j] = max(peaks[j], cash[j])
            drawdown[j] = max(drawdown[j], 1 - cash[j] / peaks[j])
    count = sum(r["count"] for r in results.values())
    loss = sum(r["loss"] for r in results.values()) / count
    ref = sum(r["reference"] for r in results.values()) / count
    final = keys[-1][0]
    return {
        "horizon": h,
        "state": final,
        "support": dict.fromkeys(STATES, 0) | dict(support),
        "volatility_cutoff": cut,
        "weights": weights,
        "baseline": base,
        "expert_estimates": experts(-1),
        "estimate": forecast(-1) if support[final] >= 8 else None,
        "by_state": {k: dict(v) for k, v in results.items()},
        "evaluated": count,
        "brier": loss,
        "baseline_brier": ref,
        "conditional_p": float(_conditional_p(reference, candidate)),
        "signals": trades,
        "gate_audit": {
            "minimum_support": 8,
            "floor": 0.55,
            "threshold": max(0.55, base),
            "primary": offsets[0],
            "alternatives": offsets[1:],
            "only_alternatives_signal": not trades and any(o["signal"] for o in offsets[1:]),
        },
        "first_signals": sample,
        "passive_entry": freeze + 1,
        "passive_exit": last_exit,
        "passive_stressed_return": max(-1.0, prices[last_exit] / prices[freeze + 1] - 1 - 2 * cost / 10000),
        "net_return": cash[0] - 1,
        "stressed_return": cash[1] - 1,
        "max_drawdown": drawdown[0],
        "stressed_drawdown": drawdown[1],
        "status": "no_signals"
        if trades == 0
        else "insufficient"
        if trades < 8 or support[final] < 8
        else "review_only"
        if loss < ref and cash[1] > 1
        else "retain_baseline",
    }


def compare(prices, origin, cost=10):
    if not 96 <= origin <= len(prices) <= 20000 or not 0 <= cost <= 10000 or not all(1e-8 <= v <= 1e12 for v in prices):
        raise ValueError("invalid price scope or costs")
    features = [None] * 20 + [_features(prices, i) for i in range(20, len(prices))]
    fit_end = 3 * origin // 5
    freeze = 4 * origin // 5
    return {
        "version": "regime-mix-v1",
        "origin": origin,
        "fit_end": fit_end,
        "evaluation_start": freeze,
        "freeze_id": digest(encoded(prices[:freeze])),
        "round_trip_bps": cost,
        "horizons": [_walk(prices, features, origin, h, cost) for h in (1, 5)],
        "execution_enabled": False,
        "automatic_deployment": False,
        "independence_verified": False,
    }
