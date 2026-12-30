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
    "动态择时": ("0.90", "0.35", "0.10"),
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


class Timing:
    """Prior-close breadth controls an exposure ceiling, never an order."""

    def __init__(self):
        self.level = self.confirm = 0

    def signal(self, short, long, count, expected, drawdown=D(0)):
        levels = ("空仓", "防御", "保守", "均衡", "积极", "激进")
        fast = D(short) / count if count else D(0)
        slow = D(long) / count if count else D(0)
        if not count or count * 5 < expected * 4:
            desired, reason = 0, "预热或行情覆盖不足"
        elif fast < D("0.15") or slow < D("0.25"):
            desired, reason = 0, "短线普跌或中期趋势失效"
        elif drawdown >= D("0.06") or slow < D("0.4"):
            desired, reason = 1, "回撤或弱势防御"
        elif drawdown >= D("0.03") or fast < D("0.4"):
            desired, reason = 2, "短线转弱或回撤升高"
        elif slow >= D("0.8") and fast >= D("0.7"):
            desired, reason = 5, "长短趋势共振"
        elif slow >= D("0.6") and fast >= D("0.5"):
            desired, reason = 4, "趋势扩散"
        else:
            desired, reason = 3, "趋势中性"
        if desired > self.level:
            self.confirm += 1
            if self.confirm == 5:
                self.level += 1
                self.confirm = 0
            elif not self.level:
                reason = "等待恢复确认"
        else:
            self.level, self.confirm = desired, 0
        tier = levels[self.level]
        return {
            "tier": tier,
            "reason": reason,
            "confirmation": self.confirm,
            "breadth": str(slow) if count else None,
            "fast_breadth": str(fast) if count else None,
            "covered": count,
            "expected": expected,
            "gross": TIERS[tier][0] if self.level else "0",
            "hold_limit": (0, 3, 5, 10, 15, 20)[self.level],
        }

    def before_open(self, histories, drawdown):
        ready = [h for h in histories.values() if len(h) >= 21]
        return self.signal(
            sum(h[-1] > h[-6] for h in ready), sum(h[-1] > h[-21] for h in ready), len(ready), len(histories), drawdown
        )


class TimedProtection(Protection):
    def __init__(self):
        super().__init__()
        self.sessions = 0

    def close(self, prices, day):
        super().close(prices, day)
        if self.basis:
            self.sessions += 1

    def snapshot(self):
        return {**super().snapshot(), "held_sessions": self.sessions}
