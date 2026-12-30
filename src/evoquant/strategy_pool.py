"""One instrument, virtual sleeves, one net entry. Inputs are closed hourly bars."""

from decimal import Decimal as D
from itertools import pairwise
from statistics import correlation, pstdev

PROFILES = {"conservative": (40, 40), "balanced": (25, 55), "growth": (15, 70), "adaptive": (20, 60)}


def votes(p):
    fast, slow = sum(p[-5:]) / 5, sum(p[-20:]) / 20
    return {
        "趋势": 1 if p[-1] > fast > slow else -1 if p[-1] < fast < slow else 0,
        "突破": 1 if p[-1] > max(p[-11:-1]) else -1 if p[-1] < min(p[-11:-1]) else 0,
        "动量": 1 if all(a < b for a, b in pairwise(p[-4:])) else -1 if all(a > b for a, b in pairwise(p[-4:])) else 0,
    }


def pool(bars, bar, direction, shorts, profile, drawdown, band, friction):
    history = sorted((int(x[0]), D(x[4])) for x in bars if x[8] == "1" and int(x[0]) <= bar)[-116:]
    if len(history) != 116 or history[-1][0] != bar or any(b[0] - a[0] != 3600000 for a, b in pairwise(history)):
        raise ValueError("资金池需要连续 116 根已收盘小时线")
    prices = [v for _, v in history]
    if min(prices) <= 0:
        raise ValueError("价格无效")
    if profile == "adaptive":
        profile = (
            "conservative"
            if drawdown >= D(".03") or band == 1
            else "growth"
            if not drawdown and band == 3
            else "balanced"
        )
    reserve, ceiling = PROFILES[profile]
    current = votes(prices)
    paths = {k: [] for k in current}
    previous = dict.fromkeys(current, 0)
    for i in range(20, len(prices)):
        change = prices[i] / prices[i - 1] - 1
        for name, pos in votes(prices[i - 20 : i]).items():
            if not shorts and pos < 0:
                pos = 0
            pnl = pos * change - abs(pos - previous[name]) * friction
            if i == len(prices) - 1:
                pnl -= abs(pos) * friction
            paths[name].append(float(pnl))
            previous[name] = pos
    scores = {}
    for name, path in paths.items():
        nav = peak = 1.0
        dd = 0.0
        for r in path:
            nav *= 1 + r
            peak = max(peak, nav)
            dd = max(dd, 1 - nav / peak)
        if nav <= 1 or min(path) <= -1:
            continue
        overlap = sum(
            max(0.0, correlation(path, other))
            for other in paths.values()
            if other is not path and pstdev(path) and pstdev(other)
        )
        scores[name] = D(str((nav - 1) / ((0.001 + dd + pstdev(path)) * (1 + overlap))))
    total = sum(scores.values())
    weights = {
        name: min(D(ceiling) / 100, scores[name] / total)
        if name in scores and current[name] == direction and direction
        else D(0)
        for name in paths
    }
    return profile, D(reserve), weights


def stress_leverage(bars, bar, prices, tiers, size, free, amount, cost_bps):
    """Retain margin for a price shock, maintenance and estimated round trip."""
    ranges = [(D(x[2]), D(x[3]), D(x[4])) for x in bars if x[8] == "1" and bar - 19 * 3600000 <= int(x[0]) <= bar]
    if len(ranges) != 20 or any(not 0 < lo <= close <= hi for hi, lo, close in ranges):
        raise ValueError("缺少有效高低价")
    moves = [abs(b / a - 1) for a, b in pairwise(prices)]
    rms = (sum(x * x for x in moves) / 20).sqrt()
    shock = max(6 * rms, 2 * max(moves), max((hi - lo) / lo for hi, lo, _ in ranges))
    tier = min((x for x in tiers if D(x["maxSz"]) >= size), key=lambda x: D(x["maxSz"]))
    mmr = D(tier["mmr"])
    maximum = int(tier["maxLever"])
    if not 0 < mmr < 1 or maximum < 1:
        raise ValueError("交易所风险档位无效")
    buffer = D(".04") + shock + mmr + cost_bps / 10000
    return min(maximum, int(free / amount), int(1 / buffer))
