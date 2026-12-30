"""Offline spot-only top-of-book replay, single outstanding IOC per decision."""

import csv
import io
from decimal import ROUND_DOWN
from decimal import Decimal as D

from .data import number
from .report import digest

FIELDS = ["timestamp_ms", "symbol", "bid", "ask", "bid_size", "ask_size"]


def replay(raw: bytes, latency_ms=1000, taker_bps=10, *, pressure=50, holding=0):
    if (
        type(pressure) is not int
        or pressure not in (50, 65, 80)
        or type(holding) is not int
        or holding not in (0, 3, 10, 30)
    ):
        raise ValueError("invalid pressure or holding rule")
    threshold = D(pressure) / 100
    if (
        type(latency_ms) is not int
        or not 1 <= latency_ms <= 5000
        or type(taker_bps) is not int
        or not 0 <= taker_bps <= 100
    ):
        raise ValueError("invalid latency or fee")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if next(reader, None) != FIELDS:
        raise ValueError("需要毫秒时间戳和买卖一档价格及数量")
    previous = symbol = pending = None
    cash, qty, rate = D(10000), D(0), D(taker_bps) / 10000
    fees = D(0)
    entry = basis = None
    halted = exiting = False
    log = []
    gaps = 0
    seconds = set()
    for i, row in enumerate(reader, 1):
        if (
            i > 250000
            or len(row) != 6
            or row[1] not in ("BTC-USDT", "ETH-USDT", "AAPL.XNAS")
            or symbol
            and symbol != row[1]
        ):
            raise ValueError("只接受单一 BTC-USDT、ETH-USDT 或 AAPL.XNAS，最多 25 万行")
        symbol = row[1]
        if len(row[0]) != 13 or not row[0].isascii() or not row[0].isdigit():
            raise ValueError("需要 UTC Unix 毫秒")
        t = int(row[0])
        bid, ask, bsize, asize = [number(x, name=k) for x, k in zip(row[2:], FIELDS[2:], strict=True)]
        lot = D(1) if symbol == "AAPL.XNAS" else D("0.00000001")
        if symbol == "AAPL.XNAS" and (bsize != int(bsize) or asize != int(asize)):
            raise ValueError("美股样本要求整股数量")
        if min(bid, bsize, asize) <= 0 or ask <= bid or previous is not None and t <= previous:
            raise ValueError("报价交叉、无数量或时间非递增")
        if previous is not None and t - previous > 3000:
            gaps += 1
            pending = None
            if qty:
                exiting = True
        previous = t
        seconds.add(t // 1000)
        if cash + qty * bid * (1 - rate) <= D(9900):
            halted = True
        if pending and t >= pending[0] + latency_ms:
            sent, side, reason, requested = pending
            pending = None
            buy = side == "buy"
            price = ask if buy else bid
            size = min(requested, asize if buy else bsize)
            if buy:
                size = min(size, cash * D("0.1") / (price * (1 + rate))) if not halted else D(0)
            size = size.quantize(lot, rounding=ROUND_DOWN)
            if size:
                fee = size * price * rate
                fees += fee
                cash += (-size if buy else size) * price - fee
                qty += size if buy else -size
                if buy:
                    entry, basis = t, price
                log.append(
                    {
                        "signal_ms": sent,
                        "fill_ms": t,
                        "side": side,
                        "reason": reason,
                        "price": str(price),
                        "quantity": str(size),
                        "fee": str(fee),
                        "held_ms": t - entry,
                    }
                )
                exiting = bool(qty) and not buy
        if pending:
            continue
        imbalance = (bsize - asize) / (bsize + asize)
        if qty:
            limit = 30000 if imbalance > D("0.25") else 10000 if imbalance >= 0 else 3000
            if holding:
                limit = holding * 1000
            reason = (
                "risk_stop"
                if halted
                else "remaining_exit"
                if exiting
                else "stop_loss"
                if bid <= basis * D("0.995")
                else "reversal"
                if imbalance < D("-0.4")
                else "time_exit"
                if t - entry >= limit
                else None
            )
            if reason:
                pending = (t, "sell", reason, qty)
        elif not halted and imbalance > threshold and ask / bid <= D("1.0005"):
            pending = (t, "buy", "bid_pressure", cash * D("0.1") / (ask * (1 + rate)))
    if len(seconds) < 3 or not any(s % 60 for s in seconds) or gaps == i - 1:
        raise ValueError("缺少连续秒级报价，拒绝分钟数据")
    return {
        "schema": "evoquant.seconds/1",
        "sha256": digest(raw),
        "symbol": symbol,
        "pressure": pressure,
        "holding": holding,
        "currency": "USD" if symbol == "AAPL.XNAS" else "USDT",
        "latency_ms": latency_ms,
        "taker_bps": taker_bps,
        "quotes": i,
        "gaps": gaps,
        "cash": str(cash),
        "position": str(qty),
        "marked_equity": str(cash + qty * bid * (1 - rate)),
        "fees": str(fees),
        "risk_stop": halted,
        "pending": pending[1] if pending else None,
        "fills": log,
        "live": False,
    }
