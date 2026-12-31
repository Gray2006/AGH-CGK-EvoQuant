"""Chronological, observation-indexed probability diagnostics. No order interface."""

from math import exp, isfinite, log, sqrt


def _features(prices, i):
    # Constant work per observation, using only trailing prices.
    moves = [log(prices[j] / prices[j - 1]) for j in range(i - 9, i + 1)]
    scale = max(0.001, sqrt(sum(x * x for x in moves) / 10))
    return (1.0, moves[-1] / scale, sum(moves[-3:]) / (3 * scale), sum(moves) / (10 * scale), min(3.0, scale * 100))


def _predict(weights, x):
    z = sum(a * b for a, b in zip(weights, x, strict=True))
    return 1 / (1 + exp(-max(-25, min(25, z))))


def _run(prices, features, horizon):
    n = len(prices)
    fit = n * 3 // 5
    freeze = n * 4 // 5
    weights = [0.0] * 5
    up = count = 0
    for i in range(10, fit - horizon):
        x = features[i]
        y = int(prices[i + horizon] > prices[i])
        error = y - _predict(weights, x)
        weights = [w + 0.025 * error * f for w, f in zip(weights, x, strict=True)]
        count += 1
        up += y
    baseline = (up + 1) / (count + 2)
    bins = [[0, 0] for _ in range(5)]

    def bucket(p):
        return min(4, int(p * 5))

    for i in range(fit, freeze - horizon, horizon):
        p = _predict(weights, features[i])
        group = bins[bucket(p)]
        group[0] += 1
        group[1] += int(prices[i + horizon] > prices[i])

    def calibrated(p):
        samples, wins = bins[bucket(p)]
        return (wins + 1) / (samples + 2) if samples >= 8 else None

    raw_loss = base_loss = cal_loss = matched_loss = 0.0
    scored = covered = 0
    for i in range(freeze, n - horizon, horizon):
        p = _predict(weights, features[i])
        y = int(prices[i + horizon] > prices[i])
        q = calibrated(p)
        raw_loss += (p - y) ** 2
        base_loss += (baseline - y) ** 2
        scored += 1
        if q is not None:
            cal_loss += (q - y) ** 2
            matched_loss += (baseline - y) ** 2
            covered += 1
    current = _predict(weights, features[n - 1])
    return {
        "horizon": horizon,
        "fit_count": count,
        "weights": weights,
        "bins": bins,
        "holdout_count": scored,
        "raw_brier": raw_loss / scored,
        "baseline_brier": base_loss / scored,
        "covered": covered,
        "calibrated_brier": cal_loss / covered if covered else None,
        "matched_baseline_brier": matched_loss / covered if covered else None,
        "estimate": current,
        "calibrated_estimate": calibrated(current),
        "status": "insufficient_coverage"
        if covered < max(8, scored * 0.8)
        else "no_gain"
        if cal_loss >= matched_loss
        else "review_only",
    }


def diagnostics(prices):
    if not 96 <= len(prices) <= 20000 or not all(isfinite(p) and 1e-8 <= p <= 1e12 for p in prices):
        raise ValueError("require 96..20000 bounded positive prices")
    features = {i: _features(prices, i) for i in range(10, len(prices))}
    return {
        "model": "logistic-trailing-v1",
        "observations": len(prices),
        "fit_end_exclusive": len(prices) * 3 // 5,
        "freeze_end_exclusive": len(prices) * 4 // 5,
        "horizons": [_run(prices, features, h) for h in (1, 5)],
        "deployment_allowed": False,
    }
