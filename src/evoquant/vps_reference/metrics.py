"""Pure UTC reference measures (VPS MIT code)."""

from __future__ import annotations

import math
import time


def _daily(equity: list[dict]) -> list[tuple[str, float]]:
    """[{ts, equity}] → 按 UTC 日取最后一点。"""
    out: dict[str, float] = {}
    for r in equity or []:
        try:
            ts = float(r["ts"])
            eq = float(r["equity"])
        except (KeyError, TypeError, ValueError):
            continue
        key = time.strftime("%Y-%m-%d", time.gmtime(ts))
        out[key] = eq  # 后写覆盖,即当天最后一点
    return sorted(out.items())


def sharpe(returns: list[float], periods: int = 365) -> float:
    n = len(returns)
    if n < 2:
        return 0.0
    m = sum(returns) / n
    var = sum((r - m) ** 2 for r in returns) / (n - 1)
    sd = math.sqrt(var)
    if sd <= 0:
        return 0.0
    return m / sd * math.sqrt(periods)


def sortino(returns: list[float], periods: int = 365) -> float:
    n = len(returns)
    if n < 2:
        return 0.0
    m = sum(returns) / n
    downside = [min(0.0, r) for r in returns]
    dd = math.sqrt(sum(x * x for x in downside) / (n - 1))
    if dd <= 0:
        return 0.0
    return m / dd * math.sqrt(periods)
