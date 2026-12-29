"""Pure VPS reference factors; vendored MIT license."""

from __future__ import annotations

import math

DEFAULT_WEIGHTS = {"mom20": 0.10, "mom60": 0.05, "rev5": 0.30, "lowvol": 0.32, "trend": 0.10, "volz": 0.13}

FACTOR_NAMES = {
    "mom20": "20期动量",
    "mom60": "60期动量",
    "rev5": "5期反转",
    "lowvol": "20期低波",
    "trend": "均线结构",
    "volz": "量能确认",
}


def _ema(vals: list[float], n: int) -> float:
    if not vals:
        return 0.0
    k = 2.0 / (n + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def _std(vals: list[float]) -> float:
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1))


def atr_pct(bars: list[dict], n: int = 14) -> float:
    """ATR 占现价的比例,用于止损宽度。"""
    if len(bars) < n + 1:
        return 0.0
    trs = []
    for i in range(len(bars) - n, len(bars)):
        h, l = float(bars[i]["h"]), float(bars[i]["l"])
        pc = float(bars[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs) / len(trs)
    last = float(bars[-1]["c"])
    return atr / last if last > 0 else 0.0


def factor_values(bars: list[dict]) -> dict:
    """单币原始因子值。数据不够就返回空。"""
    c = [float(b["c"]) for b in bars]
    v = [float(b["v"]) for b in bars]
    if len(c) < 61 or c[-1] <= 0:
        return {}
    out = {
        "mom20": c[-1] / c[-21] - 1 if c[-21] > 0 else 0.0,
        "mom60": c[-1] / c[-61] - 1 if c[-61] > 0 else 0.0,
        "rev5": -(c[-1] / c[-6] - 1) if c[-6] > 0 else 0.0,
    }
    rets = [(c[i] / c[i - 1] - 1) for i in range(len(c) - 20, len(c)) if c[i - 1] > 0]
    out["lowvol"] = -_std(rets)
    ema20, ema60 = _ema(c[-40:], 20), _ema(c[-80:], 60)
    out["trend"] = ema20 / ema60 - 1 if ema60 > 0 else 0.0
    v20 = v[-20:]
    m = sum(v20) / len(v20)
    s = _std(v20)
    out["volz"] = (v[-1] - m) / s if s > 0 else 0.0
    return out


def btc_regime(btc_bars: list[dict], strict: bool = False) -> dict:
    """大盘状态。山寨跟着 BTC 走,BTC 破位时再强的币也不该开新仓。

    判定只看一条硬线:现价是否在 EMA60 之上。
    早先版本要求「破位 + 均线空头 + 60 根跌 8%」三条同时成立,
    结果单边阴跌里三条永远凑不齐,一路开多一路亏 —— 回测 37 天 -22% 就是这么来的。
    改成单条件后,趋势市里少开仓,但不在下跌通道里做多。
    mom60 只作为强度信息带出去,不参与判定。

    strict=True 时再加一条:60 根动量必须为正。等于只在 BTC 明确上涨时才做多,
    熊市里基本空仓 —— 回测里这一档的收益最稳。
    """
    c = [float(b["c"]) for b in btc_bars]
    if len(c) < 61 or c[-1] <= 0:
        return {"ok": True, "risk_off": False, "reason": "数据不足", "mom60": 0.0}
    ema20, ema60 = _ema(c[-40:], 20), _ema(c[-80:], 60)
    above = c[-1] > ema60
    structure = ema20 > ema60
    mom60 = c[-1] / c[-61] - 1 if c[-61] > 0 else 0.0
    risk_off = (not above) or (strict and mom60 <= 0)
    return {
        "ok": not risk_off,
        "risk_off": risk_off,
        "above_ema60": bool(above),
        "ema20_above_60": bool(structure),
        "mom60": round(mom60, 4),
        "reason": (
            "BTC 在 EMA60 下方,暂停开多"
            if not above
            else ("BTC 60 根动量为负,暂停开多" if risk_off else "BTC 站上 EMA60,允许开多")
        ),
    }


def breadth(scores: list[dict]) -> float:
    """市场宽度:池内 score 为正的比例。全池转弱时不开新仓。"""
    if not scores:
        return 0.5
    pos = sum(1 for s in scores if s.get("score", 0) > 0)
    return pos / len(scores)


def targets(scores, top_pct, min_buy, min_sell):
    """Fixed cross-sectional reference target selection, no model or network."""
    if not scores:
        return [], []
    k = max(1, round(len(scores) * top_pct))
    ordered = sorted(scores, key=lambda x: -x["score"])
    buy = [s for s in ordered[:k] if s["score"] > min_buy]
    sell = [s for s in sorted(scores, key=lambda x: x["score"])[:k] if s["score"] < -min_sell]
    return buy, sell
