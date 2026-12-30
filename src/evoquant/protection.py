"""Close-confirmed trailing exits. All quantities are actual fills."""

from decimal import Decimal as D
from itertools import pairwise


class Protection:
    def __init__(self):
        self.basis = self.peak = self.floor = D(0)
        self.trigger = None
        self.trigger_day = None
        self.cooldown = 0

    def fill(self, before, after, price):
        if not after:
            self.__init__()
            self.cooldown = 3
        elif after > before:
            self.basis = (before * self.basis + (after - before) * price) / after

    def close(self, prices, day):
        if not self.basis:
            self.cooldown = max(0, self.cooldown - 1)
            return
        if self.trigger:
            return
        last = prices[-1]
        self.peak = max(self.peak, last, self.basis)
        moves = [abs(b / a - 1) for a, b in pairwise(prices[-21:])]
        distance = min(D("0.08"), max(D("0.02"), 3 * sum(moves, D(0)) / max(1, len(moves))))
        if self.peak >= self.basis * (1 + 2 * distance):
            distance /= 2
        self.floor = max(self.floor, self.peak * (1 - distance))
        if last <= self.floor:
            self.trigger_day = day
            self.trigger = "trailing_profit" if self.floor > self.basis else "stop_loss"

    def snapshot(self):
        return {
            "average_fill": str(self.basis),
            "peak": str(self.peak),
            "stop": str(self.floor),
            "trigger": self.trigger,
            "trigger_day": self.trigger_day,
            "cooldown": self.cooldown,
        }


TIERS = {
    "防御": ("0.25", "0.10", "0.04"),
    "保守": ("0.45", "0.15", "0.06"),
    "均衡": ("0.70", "0.25", "0.10"),
    "积极": ("0.80", "0.30", "0.13"),
    "激进": ("0.90", "0.35", "0.16"),
    "动态": ("0.90", "0.35", "0.10"),
}


class Regime:
    """Five-session confirmation to raise risk. Cuts need no confirmation."""

    def __init__(self):
        self.level = 1
        self.confirm = 0

    def before_open(self, histories, drawdown):
        lookback = 20
        vol = breadth = None
        if drawdown >= D("0.06"):
            desired, reason = 0, "回撤防御"
        elif min(map(len, histories.values())) <= lookback:
            desired, reason = 1, "预热期"
        else:
            paths = [h[-lookback - 1 :] for h in histories.values()]
            breadth = D(sum(x[-1] > x[0] for x in paths)) / len(paths)
            vol = max((sum((b / a - 1) ** 2 for a, b in pairwise(x)) / lookback).sqrt() for x in paths)
            if vol >= D("0.04") or breadth < D("0.25"):
                desired, reason = 0, "高波动或普跌"
            elif vol >= D("0.025") or drawdown >= D("0.03"):
                desired, reason = 1, "波动或回撤升高"
            elif vol < D("0.012") and breadth >= D("0.8") and drawdown < D("0.01"):
                desired, reason = 4, "低波动且普涨"
            elif vol < D("0.02") and breadth >= D("0.6"):
                desired, reason = 3, "趋势扩散"
            else:
                desired, reason = 2, "中性"
        if desired > self.level:
            self.confirm += 1
            if self.confirm == 5:
                self.level += 1
                self.confirm = 0
        else:
            self.level = desired
            self.confirm = 0
        return {
            "tier": tuple(TIERS)[self.level],
            "reason": reason,
            "confirmation": self.confirm,
            "volatility": str(vol) if vol is not None else None,
            "breadth": str(breadth) if breadth is not None else None,
        }
