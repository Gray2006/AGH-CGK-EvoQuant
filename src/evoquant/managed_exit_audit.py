"""Independent close-to-next-open simulated exit evidence and journal replay.

No real account access, no orders outside an explicitly seeded simulated book.
This reference models one initial lot per instrument and bounded partial exits,
not the production managed-account scheduler or a certified exchange model.
"""
from __future__ import annotations

import argparse
import re
from datetime import date, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise
from pathlib import Path

from .ledger import PaperLedger
from .managed_risk_audit import _decimal, _fields, _int, _read, _session, _stamp
from .paper import PaperJournal, _apply, _state
from .report import digest, encoded

D = Decimal
SCHEMA = "evoquant.managed-exit-audit-input/1"
REPORT = "evoquant.managed-exit-audit-report/1"
MAX_REPORT_BYTES = 32 * 1024 * 1024
STATE_SUMMARY_KEYS = ("currency", "session", "settled_cash", "available_cash", "frozen_cash", "unsettled_cash", "positions")


def _position_fields(p):
    _fields(p, {"symbol", "lots", "entry_price", "entry_fee", "sell_fee", "hard_stop", "take_profit", "trailing", "dynamic", "vol_lookback", "vol_multiplier", "trailing_min", "trailing_max"})
    if type(p["symbol"]) is not str or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,31}", p["symbol"]):
        raise ValueError("canonical symbol required")
    _int(p["lots"], 1, 1000000)
    _int(p["entry_price"], 1, 1000000000)
    for k in ("entry_fee", "sell_fee"):
        _int(p[k], 0, 10000000)
    for k in ("hard_stop", "take_profit", "trailing", "trailing_min", "trailing_max"):
        _decimal(p[k], ratio=True)
    if not D(p["trailing_min"]) <= D(p["trailing"]) <= D(p["trailing_max"]) < 1:
        raise ValueError("invalid bounded trailing distances")
    if type(p["dynamic"]) is not bool:
        raise ValueError("explicit dynamic toggle required")
    _int(p["vol_lookback"], 3, 60)
    _int(p["vol_multiplier"], 1, 10)


def _validate(m):
    _fields(m, {"schema", "currency", "cash", "positions", "rows"})
    if m["schema"] != SCHEMA or type(m["currency"]) is not str or not re.fullmatch(r"[A-Z]{3,8}", m["currency"]):
        raise ValueError("one declared common currency required")
    _int(m["cash"], 1, 1000000000000000)
    positions = m["positions"]
    if type(positions) is not list or not 1 <= len(positions) <= 8:
        raise ValueError("1..8 simulated seeded positions required")
    for p in positions:
        _position_fields(p)
    symbols = [p["symbol"] for p in positions]
    if symbols != sorted(set(symbols)):
        raise ValueError("positions must be canonical, unique and sorted")
    if sum(p["lots"] * p["entry_price"] + p["entry_fee"] for p in positions) > m["cash"]:
        raise ValueError("insufficient initial simulation funding")
    rows = m["rows"]
    if type(rows) is not list or not 2 <= len(rows) <= 1000:
        raise ValueError("2..1000 sessions required")
    last_day = last_close = None
    for row in rows:
        _fields(row, {"session", "open_at", "close_at", "quotes"})
        day = _session(row["session"])
        op, cl = _stamp(row["open_at"]), _stamp(row["close_at"])
        if op.date() != day or not op < cl or cl - op > timedelta(days=1) or (last_day is not None and (day <= last_day or op <= last_close)):
            raise ValueError("ordered nonoverlapping session boundaries required")
        last_day, last_close = day, cl
        _fields(row["quotes"], set(symbols))
        for q in row["quotes"].values():
            _fields(q, {"open_price", "sellable_lots", "open_quality", "close_price", "close_available_at", "close_quality", "source_sha256"})
            if q["open_quality"] not in ("verified", "missing", "suspended") or q["close_quality"] not in ("verified", "missing", "stale"):
                raise ValueError("invalid quality category")
            cap = _int(q["sellable_lots"], 0, 1000000)
            if q["open_quality"] == "verified":
                _int(q["open_price"], 1, 1000000000)
            elif q["open_price"] is not None or cap:
                raise ValueError("unavailable open cannot carry execution data")
            if q["close_quality"] == "verified":
                _int(q["close_price"], 1, 1000000000)
                if _stamp(q["close_available_at"]) < cl:
                    raise ValueError("close knowledge cannot precede close")
                if type(q["source_sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", q["source_sha256"]):
                    raise ValueError("declared close source required")
            elif any(q[k] is not None for k in ("close_price", "close_available_at", "source_sha256")):
                raise ValueError("missing/stale closes cannot carry usable prices")


def _seed(p):
    order_id = "seed-" + p["symbol"]
    return [
        {"id": order_id + "-submit", "action": "submit", "order_id": order_id, "order": {"symbol": p["symbol"], "side": "buy", "lots": p["lots"], "limit": p["entry_price"], "fee": p["entry_fee"]}},
        {"id": order_id + "-fill", "action": "fill", "order_id": order_id, "price": p["entry_price"], "cash_delay": 0},
    ]


def _trail_distance(p, known):
    base = D(p["trailing"])
    n = p["vol_lookback"]
    if not p["dynamic"] or len(known) < n + 1:
        return base, "fixed" if not p["dynamic"] else "warmup_fixed"
    close = [D(q["close_price"]) for q in known[-(n + 1):]]
    returns = [b / a - 1 for a, b in pairwise(close)]
    mean = sum(returns, D(0)) / n
    vol = (sum(((x - mean) ** 2 for x in returns), D(0)) / n).sqrt()
    return max(D(p["trailing_min"]), min(D(p["trailing_max"]), vol * p["vol_multiplier"])), "dynamic_prior_volatility"


def _trigger(p, history, decision, prior_trailing_floor):
    # Only closes received strictly before the simulated open can contribute.
    known = [q if q["close_quality"] == "verified" and _stamp(q["close_available_at"]) < decision else None for q in history]
    evidence = digest(encoded([q if q is not None else {"status": "not_available"} for q in known]))
    if not known or any(q is None for q in known):
        return None, evidence, "incomplete_close_history"
    latest = D(known[-1]["close_price"])
    peak = max(D(p["entry_price"]), *(D(q["close_price"]) for q in known))
    distance, distance_mode = _trail_distance(p, known)
    thresholds = {
        "hard_stop": D(p["entry_price"]) * (1 - D(p["hard_stop"])),
        "trailing_stop": peak * (1 - distance),
        "take_profit": D(p["entry_price"]) * (1 + D(p["take_profit"])),
    }
    # Never loosen an already observed exit threshold when volatility expands.
    thresholds["trailing_stop"] = max(thresholds["trailing_stop"], prior_trailing_floor)
    reasons = [k for k in ("hard_stop", "trailing_stop") if latest <= thresholds[k]]
    if latest >= thresholds["take_profit"]:
        reasons.append("take_profit")
    return {"reasons": reasons, "observed_close": int(latest), "observed_peak": int(peak), "distance": format(distance, "f"), "distance_mode": distance_mode, "thresholds": {k: format(v, "f") for k, v in thresholds.items()}}, evidence, "complete_close_history"


def build(m):
    _validate(m)
    book = PaperLedger(m["currency"], m["cash"])
    seed = [e for p in m["positions"] for e in _seed(p)]
    for e in seed:
        _apply(book, e)
    initial = _state(book)
    pending = {}
    histories = {p["symbol"]: [] for p in m["positions"]}
    trailing_floor = {p["symbol"]: D(0) for p in m["positions"]}
    sessions = []
    with localcontext() as ctx:
        ctx.prec = 44
        for i, row in enumerate(m["rows"]):
            events, decisions = [], []
            for p in m["positions"]:
                symbol = p["symbol"]
                before = book.holdings(symbol)
                q = row["quotes"][symbol]
                signal, evidence, quality = _trigger(p, histories[symbol], _stamp(row["open_at"]), trailing_floor[symbol])
                if signal:
                    trailing_floor[symbol] = D(signal["thresholds"]["trailing_stop"])
                if before and symbol not in pending and signal and signal["reasons"]:
                    pending[symbol] = {"trigger_session": m["rows"][i - 1]["session"], "decision_session": row["session"], "reasons": signal["reasons"], "primary_reason": signal["reasons"][0], "evidence_sha256": evidence}
                intent = pending.get(symbol)
                fill_lots = 0
                fee = 0
                if not before:
                    status = "position_closed"
                elif intent is None:
                    status = "not_triggered" if signal is not None else "unassessed"
                elif q["open_quality"] != "verified":
                    status = "blocked_missing_or_suspended_open"
                elif q["sellable_lots"] == 0:
                    status = "blocked_no_sellable_lots"
                else:
                    candidate = min(before, q["sellable_lots"])
                    if candidate * q["open_price"] < p["sell_fee"]:
                        status = "blocked_fee_exceeds_proceeds"
                    else:
                        order_id = f"exit-{row['session']}-{symbol}"
                        fee = p["sell_fee"]
                        pair = [
                            {"id": order_id + "-submit", "action": "submit", "order_id": order_id, "order": {"symbol": symbol, "side": "sell", "lots": candidate, "limit": q["open_price"], "fee": fee}},
                            {"id": order_id + "-fill", "action": "fill", "order_id": order_id, "price": q["open_price"], "cash_delay": 0},
                        ]
                        for e in pair:
                            _apply(book, e)
                        events.extend(pair)
                        fill_lots = candidate
                        status = "filled" if candidate == before else "partially_filled"
                        if status == "filled":
                            pending.pop(symbol)
                decisions.append({"symbol": symbol, "before_lots": before, "signal": signal, "signal_quality": quality, "signal_evidence_sha256": evidence, "exit_intent": intent, "execution_status": status, "fill_lots": fill_lots, "fill_price": q["open_price"] if fill_lots else None, "fee": fee, "after_lots": book.holdings(symbol)})
                # Current close is registered only AFTER this session's decision.
                histories[symbol].append({k: q[k] for k in ("close_quality", "close_available_at", "close_price", "source_sha256")})
            advance = {"id": f"advance-{row['session']}", "action": "advance"}
            _apply(book, advance)
            events.append(advance)
            state = _state(book)
            sessions.append({"session": row["session"], "decisions": decisions, "events": events,
                "state_sha256": digest(encoded(state)), "state_after": {k: state[k] for k in STATE_SUMMARY_KEYS}})
    return {"schema": REPORT, "manifest_sha256": digest(encoded(m)), "limitations": "simulated whole-lot, instant settlement, declared open capacity; no live orders or intrabar ordering, external authenticity unverified", "seed_events": seed, "initial_state": initial, "sessions": sessions, "final_state": _state(book)}


def verify(m, report):
    if encoded(build(m)) != encoded(report):
        raise ValueError("managed exit report mismatch")
    return True


def replay_to_new_journal(m, report, path):
    """Independent replay into a fresh simulator only, with one atomic batch per session."""
    verify(m, report)
    j = PaperJournal.create(path, currency=m["currency"], cash=m["cash"])
    j.apply_many(report["seed_events"])
    if j.status()["state"] != report["initial_state"]:
        raise ValueError("seed state differs")
    for session in report["sessions"]:
        j = PaperJournal(path)
        j.apply_many(session["events"])
        if digest(encoded(j.status()["state"])) != session["state_sha256"]:
            raise ValueError("session journal replay differs")
        retry = j.apply_many(session["events"])
        if not all(x["replayed"] for x in retry) or digest(encoded(j.status()["state"])) != session["state_sha256"]:
            raise ValueError("duplicate event not idempotent")
    return j.status()


def demo():
    base = {"symbol": "DEMO-A", "lots": 10, "entry_price": 1000, "entry_fee": 5, "sell_fee": 5, "hard_stop": "0.10", "take_profit": "0.30", "trailing": "0.08", "dynamic": True, "vol_lookback": 3, "vol_multiplier": 3, "trailing_min": "0.04", "trailing_max": "0.15"}
    m = {"schema": SCHEMA, "currency": "CNY", "cash": 20000, "positions": [base], "rows": []}
    for i, close in enumerate([1000, 1020, 1060, 1100, 1080, 880, 970, 960, 1100]):
        day = date(2024, 1, 1) + timedelta(days=i)
        q = {"open_price": close - 10, "sellable_lots": 10, "open_quality": "verified", "close_price": close, "close_available_at": f"{day}T15:30:00Z", "close_quality": "verified", "source_sha256": digest(f"demo-close-{i}".encode())}
        if i == 6:
            q.update(open_price=None, sellable_lots=0, open_quality="suspended")
        elif i == 7:
            q["sellable_lots"] = 4
        m["rows"].append({"session": day.isoformat(), "open_at": f"{day}T08:00:00Z", "close_at": f"{day}T15:00:00Z", "quotes": {"DEMO-A": q}})
    return m


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--demo-out", type=Path)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--verify", type=Path)
    p.add_argument("--journal", type=Path)
    a = p.parse_args(argv)
    if a.demo_out and not (a.manifest or a.out or a.verify or a.journal):
        with a.demo_out.open("xb") as f:
            f.write(encoded(demo()))
        return 0
    if not a.manifest or bool(a.out) == bool(a.verify) or a.demo_out or (a.journal and not a.verify):
        p.error("choose --demo-out or --manifest with --out/--verify; --journal only with --verify")
    m = _read(a.manifest)
    if a.verify:
        report = _read(a.verify, max_bytes=MAX_REPORT_BYTES)
        verify(m, report)
        if a.journal:
            replay_to_new_journal(m, report, a.journal)
        print("Managed exit audit replay PASS")
    else:
        raw = encoded(build(m))
        if len(raw) > MAX_REPORT_BYTES:
            raise ValueError("exit report exceeds bounded output size")
        with a.out.open("xb") as f:
            f.write(raw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
