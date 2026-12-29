"""Offline-only, linear same-currency perpetual research with causal bar execution.

No exchange/broker module, credentials, orders or network. A declared model, not an
exchange-accurate liquidation engine. Intra-bar path, tiers and depth are unknown.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from pathlib import Path

from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object

D = Decimal
ZERO = D(0)
SCHEMA = "evoquant.linear-swap-input/1"
REPORT = "evoquant.linear-swap-research/1"
CONFIG = {
    "initial_cash": "10000",
    "leverage": "2",
    "gross_cap": "0.8",
    "asset_cap": "0.4",
    "risk_budget": "0.01",
    "atr_multiple": "2",
    "fee_bps": "5",
    "slip_bps": "5",
    "maintenance": "0.01",
    "liquidation_bps": "20",
    "max_drawdown": "0.15",
    "turnover_cap": "1",
    "participation": "0.01",
    "max_entries_per_day": 4,
    "daily_loss": "0.04",
    "loss_pause": 3,
    "pause_bars": 4,
}
STRATEGIES = ("momentum", "reversal", "balanced")
BAR_KEYS = {"open_at", "close_at", "available_at", "open", "high", "low", "close", "volume", "funding_rate", "tradable"}


def _decimal(value, lo, hi):
    if type(value) is not str or len(value) > 24 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]{1,8})?", value):
        raise ValueError("use finite explicit decimal strings, at most eight decimal places")
    x = D(value)
    if not D(lo) <= x <= D(hi):
        raise ValueError("decimal outside declared research bounds")
    return x


def _integer(value, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("integer outside research bounds")
    return value


def _ts(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        raise ValueError("timestamps must be exact UTC seconds")
    return datetime.fromisoformat(value)


def _str(x):
    return format(x.normalize(), "f") if x else "0"


def _step(x, step, rounding=ROUND_FLOOR):
    return (x / step).to_integral_value(rounding=rounding) * step


@dataclass(frozen=True)
class Bar:
    opened: datetime
    closed: datetime
    available: datetime
    o: D
    h: D
    l: D
    c: D
    volume: D
    funding: D
    tradable: bool


@dataclass(frozen=True)
class Asset:
    symbol: str
    tick: D
    lot: D
    multiplier: D
    bars: tuple[Bar, ...]


def _config(raw):
    if type(raw) is not dict or set(raw) != set(CONFIG):
        raise ValueError("freeze every margin, risk and cost parameter")
    bounds = {
        "initial_cash": ("1", "100000000"),
        "leverage": ("1", "5"),
        "gross_cap": ("0.01", "2"),
        "asset_cap": ("0.01", "1"),
        "risk_budget": ("0.0001", "0.05"),
        "atr_multiple": ("1", "10"),
        "fee_bps": ("0", "100"),
        "slip_bps": ("0", "100"),
        "maintenance": ("0.001", "0.1"),
        "liquidation_bps": ("0", "100"),
        "max_drawdown": ("0.01", "0.5"),
        "turnover_cap": ("0.01", "3"),
        "participation": ("0.0001", "0.1"),
        "daily_loss": ("0.001", "0.5"),
    }
    out = {k: _decimal(raw[k], *b) for k, b in bounds.items()}
    for k, hi in (("max_entries_per_day", 20), ("loss_pause", 20), ("pause_bars", 120)):
        out[k] = _integer(raw[k], 1, hi)
    if not out["asset_cap"] <= out["gross_cap"] <= out["leverage"]:
        raise ValueError("asset/gross/leverage caps inconsistent")
    if out["maintenance"] >= 1 / out["leverage"]:
        raise ValueError("maintenance must be below initial margin")
    return out


def _load(raw):
    keys = {
        "schema",
        "currency",
        "source",
        "vintage",
        "as_of",
        "bar_seconds",
        "config",
        "catalog",
        "train_bars",
        "assets",
    }
    if type(raw) is not dict or set(raw) != keys or raw["schema"] != SCHEMA or raw["currency"] != "USDT":
        raise ValueError("only explicit linear USDT contract research inputs are supported")
    for k in ("source", "vintage"):
        if type(raw[k]) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", raw[k]):
            raise ValueError("declare bounded non-secret source and vintage labels")
    cutoff = _ts(raw["as_of"])
    seconds = _integer(raw["bar_seconds"], 60, 86400)
    cfg = _config(raw["config"])
    catalog = raw["catalog"]
    if type(catalog) is not list or not 1 <= len(catalog) <= 6:
        raise ValueError("declare 1..6 candidates before measuring")
    candidates = []
    for c in catalog:
        if type(c) is not dict or set(c) != {"factor", "lookback"} or c["factor"] not in STRATEGIES:
            raise ValueError("unsupported fixed factor")
        ident = (c["factor"], _integer(c["lookback"], 3, 60))
        if ident in candidates:
            raise ValueError("duplicate candidate")
        candidates.append(ident)
    if type(raw["assets"]) is not list or not 2 <= len(raw["assets"]) <= 8:
        raise ValueError("require 2..8 synchronized linear contracts")
    assets, seen, paths = [], set(), set()
    timeline = None
    for a in raw["assets"]:
        if type(a) is not dict or set(a) != {"symbol", "tick", "lot", "multiplier", "bars"}:
            raise ValueError("invalid explicit instrument contract")
        symbol = a["symbol"]
        if type(symbol) is not str or not re.fullmatch(r"[A-Z0-9]{1,20}-USDT-SWAP", symbol) or symbol in seen:
            raise ValueError("duplicate or invalid instrument")
        seen.add(symbol)
        tick, lot, mult = (_decimal(a[k], "0.00000001", "100000") for k in ("tick", "lot", "multiplier"))
        if type(a["bars"]) is not list or not 24 <= len(a["bars"]) <= 1200:
            raise ValueError("require 24..1200 contiguous bars per contract")
        bars = []
        for b in a["bars"]:
            if type(b) is not dict or set(b) != BAR_KEYS or type(b["tradable"]) is not bool:
                raise ValueError("invalid bar or missing explicit funding/trading state")
            o, h, l, c = (_decimal(b[k], "0.00000001", "100000000") for k in ("open", "high", "low", "close"))
            if not l <= min(o, c) <= max(o, c) <= h or any(p % tick for p in (o, h, l, c)):
                raise ValueError("inconsistent OHLC or tick")
            v = _decimal(b["volume"], "0", "1000000000000")
            funding = _decimal(b["funding_rate"], "-0.05", "0.05")
            start, end, available = (_ts(b[k]) for k in ("open_at", "close_at", "available_at"))
            if end != start + timedelta(seconds=seconds - 1) or not end <= available <= cutoff:
                raise ValueError("bar clock or declared data availability invalid")
            if bars and (start != bars[-1].opened + timedelta(seconds=seconds) or bars[-1].available >= start):
                raise ValueError("missing/late/overlapping bar: no fill or lookahead substitution")
            if not b["tradable"] and v:
                raise ValueError("nontradable bar requires zero volume")
            bars.append(Bar(start, end, available, o, h, l, c, v, funding, b["tradable"]))
        times = tuple((b.opened, b.closed) for b in bars)
        if timeline is not None and times != timeline:
            raise ValueError("unaligned calendars: no silent forward fill")
        timeline = times
        # Reject exactly copied economic paths even under changed symbols/decimal spelling.
        path = digest(
            encoded(
                [
                    [_str(b.o), _str(b.h), _str(b.l), _str(b.c), _str(b.volume), _str(b.funding), b.tradable]
                    for b in bars
                ]
            )
        )
        if path in paths:
            raise ValueError("duplicate normalized market path")
        paths.add(path)
        assets.append(Asset(symbol, tick, lot, mult, tuple(bars)))
    warm = max(n for _, n in candidates)
    train = _integer(raw["train_bars"], warm + 3, len(assets[0].bars) - warm - 3)
    return cfg, tuple(sorted(assets, key=lambda a: a.symbol)), candidates, train


def _features(bars, i, n):
    # i is next opening event: strictly previous window, including previous close.
    window = bars[i - n - 1 : i]
    momentum = window[-1].c / window[0].c - 1
    ranges = [max(b.h - b.l, abs(b.h - prev.c), abs(b.l - prev.c)) for prev, b in itertools.pairwise(window)]
    atr = sum(ranges) / D(n)
    return momentum, atr


def _ranks(vals):
    # Midranks explicitly avoid alphabetical tie-based direction selection.
    size = len(vals)
    return {
        s: D(sum(y < x for y in vals.values()) * 2 + sum(y == x for y in vals.values()) - 1) / D(2 * (size - 1))
        for s, x in vals.items()
    }


def _signals(assets, i, n, factor):
    values = {a.symbol: _features(a.bars, i, n) for a in assets}
    ranks = _ranks({s: v[0] for s, v in values.items()})
    lowvol = _ranks({a.symbol: -values[a.symbol][1] / a.bars[i - 1].c for a in assets})
    scores = {
        s: (r if factor == "momentum" else 1 - r if factor == "reversal" else (r * 2 + lowvol[s]) / 3)
        for s, r in ranks.items()
    }
    # Only unique extrema; ties remain flat rather than inventing a preference.
    high, low = max(scores.values()), min(scores.values())
    result = {s: 0 for s in scores}
    if high > low:
        for target, direction in ((high, 1), (low, -1)):
            names = [s for s, score in scores.items() if score == target]
            if len(names) == 1:
                result[names[0]] = direction
    return result, values, scores


@dataclass
class Position:
    qty: D  # signed quantity in contracts
    entry: D
    margin: D
    peak: D
    distance: D


class Book:
    """One event path for both directions, costs, funding, margin and replay."""

    def __init__(self, cfg, assets, stress):
        self.cfg, self.assets = cfg, {a.symbol: a for a in assets}
        self.cash = cfg["initial_cash"]
        self.positions = {}
        self.events = []
        self.fee = cfg["fee_bps"] / 10000 * stress
        self.slip = cfg["slip_bps"] / 10000 * stress
        self.totals = {
            a.symbol: {"gross": ZERO, "fees": ZERO, "funding": ZERO, "turnover": ZERO, "slippage": ZERO, "fills": 0}
            for a in assets
        }

    def exposure(self, marks):
        return sum(abs(p.qty) * self.assets[s].multiplier * marks[s] for s, p in self.positions.items())

    def reserved(self):
        return sum(p.margin for p in self.positions.values())

    def unrealized(self, marks):
        return sum((marks[s] - p.entry) * p.qty * self.assets[s].multiplier for s, p in self.positions.items())

    def equity(self, marks):
        return self.cash + self.unrealized(marks)

    def funding(self, symbol, rate, mark, stamp):
        p = self.positions.get(symbol)
        if p is None or not rate:
            return
        amount = -p.qty * self.assets[symbol].multiplier * mark * rate
        self.cash += amount
        self.totals[symbol]["funding"] += amount
        self.events.append(
            {
                "kind": "funding",
                "symbol": symbol,
                "at": stamp,
                "amount": _str(amount),
                "rate": _str(rate),
                "mark": _str(mark),
                "collateral": _str(self.cash),
            }
        )

    def fill(self, symbol, signed_qty, mark, stamp, reason, *, distance=ZERO, liquidation=False):
        a = self.assets[symbol]
        buy = signed_qty > 0
        price = _step(mark * (1 + self.slip if buy else 1 - self.slip), a.tick, ROUND_CEILING if buy else ROUND_FLOOR)
        if price <= 0 or not signed_qty or abs(signed_qty) % a.lot:
            raise ValueError("unrepresentable simulated fill")
        notional = abs(signed_qty) * a.multiplier * price
        fee = notional * (self.fee + (self.cfg["liquidation_bps"] / 10000 if liquidation else ZERO))
        slippage = abs(price - mark) * abs(signed_qty) * a.multiplier
        gross = ZERO
        p = self.positions.get(symbol)
        if p is not None:
            if signed_qty * p.qty >= 0 or abs(signed_qty) > abs(p.qty):
                raise ValueError("only reduce existing position, no hidden reversal or pyramiding")
            gross = (-signed_qty) * (price - p.entry) * a.multiplier
            remainder = p.qty + signed_qty
            if remainder:
                self.positions[symbol] = Position(
                    remainder, p.entry, p.margin * abs(remainder) / abs(p.qty), p.peak, p.distance
                )
            else:
                del self.positions[symbol]
        else:
            margin = notional / self.cfg["leverage"]
            if margin + fee > self.cash - self.reserved():
                raise ValueError("insufficient simulated collateral")
            self.positions[symbol] = Position(signed_qty, price, margin, price, distance)
        self.cash += gross - fee
        t = self.totals[symbol]
        t["gross"] += gross
        t["fees"] += fee
        t["turnover"] += notional
        t["slippage"] += slippage
        t["fills"] += 1
        self.events.append(
            {
                "kind": "fill",
                "symbol": symbol,
                "at": stamp,
                "reason": reason,
                "quantity": _str(signed_qty),
                "mark": _str(mark),
                "price": _str(price),
                "notional": _str(notional),
                "gross": _str(gross),
                "fee": _str(fee),
                "slippage": _str(slippage),
                "collateral": _str(self.cash),
            }
        )
        return gross - fee, notional

    def close(self, symbol, mark, stamp, reason, cap, liquidation=False):
        p = self.positions[symbol]
        a = self.assets[symbol]
        qty = min(abs(p.qty), _step(cap, a.lot))
        if not qty:
            return ZERO, ZERO, False
        # A sell below the smallest positive tick is unrepresentable, so leave
        # the exit pending instead of treating a zero quote as a fill.
        if p.qty > 0 and _step(mark * (1 - self.slip), a.tick) <= 0:
            return ZERO, ZERO, False
        gross, notion = self.fill(symbol, -qty if p.qty > 0 else qty, mark, stamp, reason, liquidation=liquidation)
        return gross, notion, symbol not in self.positions


def _stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _audit_ledger(cfg, assets, stress, events, curve, start, end):
    """Shadow replay from ordered recorded fills; never use Book state."""
    by_symbol = {a.symbol: a for a in assets}
    positions = {}
    cash = cfg["initial_cash"]
    cursor = 0
    tolerance = D("0.000000000000000001")

    def equal(x, y):
        if abs(x - y) > tolerance:
            raise ValueError("shadow ledger mismatch")

    for i, row in zip(range(start, end), curve, strict=True):
        at = _stamp(assets[0].bars[i].opened)
        capacity = {a.symbol: a.bars[i - 1].volume * cfg["participation"] if i > start else ZERO for a in assets}
        funding_seen = set()
        funding_due = {sym for sym in positions if by_symbol[sym].bars[i].funding}
        fills_started = False
        while cursor < len(events) and events[cursor]["at"] == at:
            e = events[cursor]
            symbol = e["symbol"]
            a = by_symbol[symbol]
            bar = a.bars[i]
            equal(D(e["mark"]), bar.o)
            if e["kind"] == "funding":
                if fills_started or symbol in funding_seen or symbol not in positions:
                    raise ValueError("invalid funding chronology")
                funding_seen.add(symbol)
                qty, entry = positions[symbol]
                amount = -qty * a.multiplier * bar.o * bar.funding
                equal(D(e["rate"]), bar.funding)
                equal(D(e["amount"]), amount)
                cash += amount
            elif e["kind"] == "fill":
                fills_started = True
                qty, price = D(e["quantity"]), D(e["price"])
                if not qty or abs(qty) % a.lot or price % a.tick or not bar.tradable:
                    raise ValueError("invalid simulated fill")
                capacity[symbol] -= abs(qty)
                if capacity[symbol] < 0:
                    raise ValueError("prior completed volume exceeded")
                slip = cfg["slip_bps"] * stress / 10000
                target = _step(
                    bar.o * (1 + slip if qty > 0 else 1 - slip), a.tick, ROUND_CEILING if qty > 0 else ROUND_FLOOR
                )
                equal(price, target)
                notional = abs(qty) * price * a.multiplier
                equal(D(e["notional"]), notional)
                equal(D(e["slippage"]), abs(price - bar.o) * abs(qty) * a.multiplier)
                fee = (
                    notional
                    * (cfg["fee_bps"] * stress + (cfg["liquidation_bps"] if e["reason"] == "maintenance" else ZERO))
                    / 10000
                )
                equal(D(e["fee"]), fee)
                gain = ZERO
                if symbol in positions:
                    old, entry = positions[symbol]
                    if e["reason"] == "entry" or old * qty >= 0 or abs(qty) > abs(old):
                        raise ValueError("invalid reduce-only fill")
                    gain = -qty * (price - entry) * a.multiplier
                    if old + qty:
                        positions[symbol] = old + qty, entry
                    else:
                        del positions[symbol]
                else:
                    if e["reason"] != "entry":
                        raise ValueError("unexpected entry")
                    positions[symbol] = qty, price
                equal(gain, D(e["gross"]))
                cash += gain - fee
            else:
                raise ValueError("unknown ledger event")
            equal(cash, D(e["collateral"]))
            cursor += 1
        if funding_seen != funding_due:
            raise ValueError("missing funding event")
        equity, margin, exposure = cash, ZERO, ZERO
        for sym, (qty, entry) in positions.items():
            a = by_symbol[sym]
            mark = a.bars[i].c
            equity += qty * a.multiplier * (mark - entry)
            margin += abs(qty) * a.multiplier * entry / cfg["leverage"]
            exposure += abs(qty) * a.multiplier * mark
        if row["at"] != _stamp(assets[0].bars[i].closed) or row["positions"] != {
            x: _str(p[0]) for x, p in positions.items()
        }:
            raise ValueError("shadow position or timestamp mismatch")
        equal(D(row["equity"]), equity)
        equal(D(row["collateral"]), cash)
        equal(D(row["reserved_margin"]), margin)
        equal(D(row["exposure"]), exposure)
    if cursor != len(events):
        raise ValueError("unreplayed event")
    return len(curve)


def _run(cfg, assets, candidate, stress, start, end):
    factor, n = candidate
    book = Book(cfg, assets, D(stress))
    peak = cfg["initial_cash"]
    maxdd = ZERO
    halted = False
    liquidation_events = 0
    day = None
    day_start = peak
    day_turnover = ZERO
    day_halted = False
    liquidation_pending = False
    prior_equity = peak
    entries = 0
    losses = {a.symbol: 0 for a in assets}
    pause_until = {a.symbol: -1 for a in assets}
    cycle_net = {a.symbol: ZERO for a in assets}
    pending_exits = {}
    cap_breach_bars = 0
    curve, decisions = [], []

    def risk(mark):
        nonlocal peak, maxdd, halted, day_halted, liquidation_pending
        equity = book.equity(mark)
        peak = max(peak, equity)
        dd = (peak - equity) / peak
        maxdd = max(maxdd, dd)
        if dd >= cfg["max_drawdown"] or equity <= 0:
            halted = True
        if day_start <= 0 or equity <= day_start * (1 - cfg["daily_loss"]):
            day_halted = True
        if book.positions and equity <= book.exposure(mark) * cfg["maintenance"]:
            halted = True
            liquidation_pending = True
            # Close only at observed, tradable marks; liquidation is an explicit
            # stress assumption, not a reconstruction of actual exchange paths.
            return True
        return False

    for i in range(start, end):
        bars = {a.symbol: a.bars[i] for a in assets}
        opened, closed = _stamp(assets[0].bars[i].opened), _stamp(assets[0].bars[i].closed)
        op = {s: b.o for s, b in bars.items()}
        cl = {s: b.c for s, b in bars.items()}
        if day != opened[:10]:
            day, day_start, day_turnover, entries = opened[:10], prior_equity, ZERO, 0
            day_halted = False
        for s, b in bars.items():
            before = book.cash
            book.funding(s, b.funding, b.o, opened)
            cycle_net[s] += book.cash - before

        if risk(op):
            liquidation_events += 1
        liquidate = liquidation_pending
        signals, values, scores = ({}, {}, {})
        if i >= start + n + 1 and factor != "cash":
            signals, values, scores = _signals(assets, i, n, factor)
        capacity = {a.symbol: a.bars[i - 1].volume * cfg["participation"] if i > start else ZERO for a in assets}
        # Capacity uses prior *completed* volume, not today's unknown volume.
        exited = set()
        for s in tuple(book.positions):
            p = book.positions[s]
            direction = 1 if p.qty > 0 else -1
            prev = book.assets[s].bars[i - 1].c
            stop = min(prev, op[s]) <= p.peak - p.distance if direction > 0 else max(prev, op[s]) >= p.peak + p.distance
            why = (
                "maintenance"
                if liquidate
                else "drawdown"
                if halted
                else pending_exits.get(s) or "trailing_exit"
                if stop or s in pending_exits
                else "factor_exit"
                if signals.get(s, 0) != direction
                else ""
            )
            if not why:
                continue
            pending_exits[s] = why
            if not bars[s].tradable:
                decisions.append({"at": opened, "symbol": s, "decision": "blocked_exit", "reason": why})
                continue
            before = abs(p.qty)
            net, notion, flat = book.close(s, op[s], opened, why, capacity[s], liquidate)
            cycle_net[s] += net
            day_turnover += notion
            capacity[s] -= before - (abs(book.positions[s].qty) if s in book.positions else ZERO)
            if notion:
                exited.add(s)
            if flat:
                pending_exits.pop(s, None)
                losses[s] = losses[s] + 1 if cycle_net[s] < 0 else 0
                cycle_net[s] = ZERO
                if losses[s] >= cfg["loss_pause"]:
                    pause_until[s] = i + cfg["pause_bars"]
                    losses[s] = 0
            elif not notion:
                decisions.append(
                    {
                        "at": opened,
                        "symbol": s,
                        "decision": "blocked_exit",
                        "reason": "prior_volume_or_unrepresentable_price",
                    }
                )
        if not book.positions:
            liquidation_pending = False
        risk(op)
        # Existing positions are never increased; do not reenter any symbol closed today.
        for s, direction in signals.items():
            if not direction or s in book.positions or s in exited:
                continue
            a = book.assets[s]
            atr = values[s][1]
            eq = book.equity(op)
            reason = None
            if halted or eq <= 0:
                reason = "drawdown_halt"
            elif day_halted or day_start <= 0 or eq <= day_start * (1 - cfg["daily_loss"]):
                reason = "daily_loss"
            elif i < pause_until[s]:
                reason = "module_pause"
            elif entries >= cfg["max_entries_per_day"]:
                reason = "entry_count"
            elif not bars[s].tradable:
                reason = "nontradable"
            elif atr <= 0:
                reason = "zero_atr"
            if reason:
                decisions.append({"at": opened, "symbol": s, "decision": "reject_entry", "reason": reason})
                continue
            # Risk budget includes stop distance and an approximate two-sided fill
            # cost, and is independently bounded by collateral, gross and turnover.
            price = _step(
                op[s] * (1 + book.slip if direction > 0 else 1 - book.slip),
                a.tick,
                ROUND_CEILING if direction > 0 else ROUND_FLOOR,
            )
            if price <= 0:
                decisions.append({"at": opened, "symbol": s, "decision": "reject_entry", "reason": "tick"})
                continue
            dist = atr * cfg["atr_multiple"]
            risk_per = (dist + 2 * (op[s] * (book.fee + book.slip) + a.tick)) * a.multiplier
            # Bound pre-entry capacity with adverse fill-price and fee impact.
            # Later mark changes can still exceed caps and are explicitly counted.
            max_px = max(price, op[s])
            cost_per_notional = (abs(price - op[s]) + price * book.fee) / max_px
            max_notional = min(
                eq * cfg["asset_cap"] / (1 + cfg["asset_cap"] * cost_per_notional),
                (eq * cfg["gross_cap"] - book.exposure(op)) / (1 + cfg["gross_cap"] * cost_per_notional),
                (min(book.cash, eq) - book.reserved()) / (1 / cfg["leverage"] + book.fee),
                day_start * cfg["turnover_cap"] - day_turnover,
            )
            qty = _step(
                max(
                    ZERO,
                    min(
                        eq * cfg["risk_budget"] / risk_per,
                        max_notional / (max_px * a.multiplier),
                        capacity[s],
                    ),
                ),
                a.lot,
            )
            if not qty:
                decisions.append(
                    {"at": opened, "symbol": s, "decision": "reject_entry", "reason": "risk_cost_or_volume"}
                )
                continue
            net, notion = book.fill(s, direction * qty, op[s], opened, "entry", distance=dist)
            cycle_net[s] += net
            day_turnover += notion
            entries += 1
            risk(op)
            decisions.append(
                {
                    "at": opened,
                    "symbol": s,
                    "decision": "entry",
                    "reason": factor,
                    "score": _str(scores[s]),
                    "atr": _str(atr),
                    "signal_available_at": _stamp(a.bars[i - 1].available),
                }
            )
        # Maintenance at a close is not a strategy signal: explicit forced event.
        # No close-price strategy fills; on a breach, attempt next observed open.
        close_breach = risk(cl)
        if close_breach:
            liquidation_events += 1
            decisions.append({"at": closed, "decision": "maintenance_breach", "reason": "next_open_exit_pending"})
        for s, p in book.positions.items():
            p.peak = max(p.peak, cl[s]) if p.qty > 0 else min(p.peak, cl[s])
        equity = book.equity(cl)
        prior_equity = equity
        cap_breach = book.exposure(cl) > max(ZERO, equity) * cfg["gross_cap"] or any(
            abs(p.qty) * book.assets[s].multiplier * cl[s] > max(ZERO, equity) * cfg["asset_cap"]
            for s, p in book.positions.items()
        )
        cap_breach_bars += int(cap_breach)
        curve.append(
            {
                "at": closed,
                "collateral": _str(book.cash),
                "equity": _str(equity),
                "reserved_margin": _str(book.reserved()),
                "exposure": _str(book.exposure(cl)),
                "halted": halted,
                "daily_halt": day_halted,
                "liquidation_pending": liquidation_pending,
                "mark_cap_breach": cap_breach,
                "pending_exits": dict(pending_exits),
                "positions": {s: _str(p.qty) for s, p in book.positions.items()},
            }
        )

    replayed_bars = _audit_ledger(cfg, assets, D(stress), book.events, curve, start, end)
    marks = {a.symbol: a.bars[end - 1].c for a in assets}
    unreal = book.unrealized(marks)
    attribution = {}
    for s, t in book.totals.items():
        p = book.positions.get(s)
        u = (marks[s] - p.entry) * p.qty * book.assets[s].multiplier if p else ZERO
        attribution[s] = {k: _str(v) if isinstance(v, D) else v for k, v in t.items()}
        attribution[s].update(unrealized=_str(u), net=_str(t["gross"] + u + t["funding"] - t["fees"]))
    # Independent event-sum reconciliation: collateral and per-instrument net must
    # reproduce equity to decimal precision (rounding only at output).
    event_delta = sum((D(e["amount"]) if e["kind"] == "funding" else D(e["gross"]) - D(e["fee"])) for e in book.events)
    equity = book.equity(marks)
    expected = cfg["initial_cash"] + event_delta + unreal
    epsilon = D("0.000000000000000001")
    if (
        abs(expected - equity) > epsilon
        or abs(sum(D(v["net"]) for v in attribution.values()) - (equity - cfg["initial_cash"])) > epsilon
    ):
        raise ValueError("independent collateral/equity attribution discrepancy")
    gross_positive = sum(max(ZERO, D(v["net"])) for v in attribution.values())
    top = max(max(ZERO, D(v["net"])) for v in attribution.values())
    return {
        "candidate": {"factor": factor, "lookback": n},
        "stress": stress,
        "start": start,
        "end": end,
        "equity": _str(equity),
        "net_return": _str(equity / cfg["initial_cash"] - 1),
        "max_drawdown": _str(maxdd),
        "fills": sum(t["fills"] for t in book.totals.values()),
        "turnover": _str(sum(t["turnover"] for t in book.totals.values()) / cfg["initial_cash"]),
        "fees": _str(sum(t["fees"] for t in book.totals.values())),
        "fees_over_initial_cash": _str(sum(t["fees"] for t in book.totals.values()) / cfg["initial_cash"]),
        "funding": _str(sum(t["funding"] for t in book.totals.values())),
        "largest_positive_net_share": _str(top / gross_positive) if gross_positive else None,
        "without_largest_positive_net": _str(equity - cfg["initial_cash"] - top),
        "halted": halted,
        "maintenance_breach_observations": liquidation_events,
        "liquidation_pending": liquidation_pending,
        "mark_cap_breach_bars": cap_breach_bars,
        "open_positions": {s: _str(p.qty) for s, p in book.positions.items()},
        "reconciled": True,
        "shadow_replayed_bars": replayed_bars,
        "attribution": attribution,
        "curve": curve,
        "events": book.events,
        "decisions": decisions,
    }


def _screen_training(cfg, assets, candidates, train):
    trials, eligible = [], []
    for candidate in candidates:
        runs = [_run(cfg, assets, candidate, stress, 0, train) for stress in (1, 2)]
        good = all(D(r["net_return"]) >= 0 and not r["halted"] and r["fills"] > 0 for r in runs)
        trials.append({"candidate": runs[0]["candidate"], "eligible": good, "runs": runs})
        if good:
            eligible.append(
                (min(D(r["net_return"]) for r in runs), -max(D(r["max_drawdown"]) for r in runs), candidate)
            )
    chosen = min(eligible, key=lambda x: (-x[0], -x[1], x[2]))[2] if eligible else ("cash", 3)
    return trials, chosen


def research(raw):
    with localcontext() as ctx:
        ctx.prec = 48
        cfg, assets, candidates, train = _load(raw)
        trials, chosen = _screen_training(cfg, assets, candidates, train)
        # One frozen winner; no evaluation of rejected candidates, no held-over
        # positions or warmup from training. Holdout starts after training boundary.
        holdout = [_run(cfg, assets, chosen, stress, train, len(assets[0].bars)) for stress in (1, 2)]
        # Training scope excludes the held-out price paths and their outcome.
        prefix = {k: v for k, v in raw.items() if k not in {"assets", "as_of"}}
        prefix["assets"] = [{**a, "bars": a["bars"][:train]} for a in raw["assets"]]
        scope = digest(encoded(prefix))
        evidence = digest(encoded(trials))
        return {
            "training_scope_sha256": scope,
            "training_evidence_sha256": evidence,
            "schema": REPORT,
            "input_sha256": digest(encoded(raw)),
            "source": raw["source"],
            "vintage": raw["vintage"],
            "train_bars": train,
            "selection": {"factor": chosen[0], "lookback": chosen[1]},
            "training": trials,
            "holdout": holdout,
            "limitations": [
                "declared_data_not_independently_certified",
                "linear_USDT_only",
                "observed_open_close_marks_not_exchange_mark_price",
                "funding_at_declared_open",
                "no_intrabar_liquidation_or_depth_model",
                "prior_completed_volume_proxy",
                "exits_may_exceed_entry_turnover_cap",
                "risk_budget_not_loss_guarantee",
                "trailing_close_observation_not_intrabar",
                "local_exploratory_holdout_not_external_preregistration",
                "no_live_orders",
                "slippage_embedded_in_fill_gross_not_deducted_twice",
            ],
        }


def run_file(path: Path, out: Path):
    report = research(read_object(path, 8 * 1024 * 1024))
    out.parent.mkdir(parents=True, exist_ok=True)
    data = encoded(report)
    if len(data) > REPORT_LIMIT:
        raise ValueError("report exceeds bounded output size")
    with out.open("xb") as f:
        f.write(data)
    return report


def verify_file(path: Path, report: Path):
    if report.is_symlink() or not report.is_file() or report.stat().st_size > REPORT_LIMIT:
        raise ValueError("report exceeds bounded output size")
    if encoded(research(read_object(path, 8 * 1024 * 1024))) != report.read_bytes():
        raise ValueError("derivatives research report or inputs changed")
    return {"verified": True, "report_sha256": digest(report.read_bytes())}


def demo(path: Path):
    start = datetime(2025, 1, 1, tzinfo=UTC)
    assets = []
    for j in range(3):
        bars = []
        px = D(100 + 20 * j)
        for i in range(120):
            o = px
            move = D(((i * 7 + j * 3) % 9) - 4) / 10 + D("0.20") * (1 - j)
            px = o + move
            t = start + timedelta(hours=i)
            bars.append(
                {
                    "open_at": _stamp(t),
                    "close_at": _stamp(t + timedelta(seconds=3599)),
                    "available_at": _stamp(t + timedelta(seconds=3599)),
                    "open": _str(o),
                    "close": _str(px),
                    "high": _str(max(o, px) + D("0.2")),
                    "low": _str(min(o, px) - D("0.2")),
                    "volume": "100000",
                    "funding_rate": "0.0001" if i % 8 == 0 else "0",
                    "tradable": True,
                }
            )
        assets.append(
            {"symbol": f"DEMO{j + 1}-USDT-SWAP", "tick": "0.01", "lot": "0.01", "multiplier": "1", "bars": bars}
        )
    raw = {
        "schema": SCHEMA,
        "currency": "USDT",
        "source": "synthetic",
        "vintage": "demo-1",
        "as_of": _stamp(start + timedelta(hours=120)),
        "bar_seconds": 3600,
        "config": dict(CONFIG),
        "catalog": [{"factor": f, "lookback": 8} for f in STRATEGIES],
        "train_bars": 60,
        "assets": assets,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(encoded(raw))
    return raw
