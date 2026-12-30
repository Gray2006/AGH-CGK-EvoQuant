"""Bounded provider-neutral intraday display evidence, never a finalized research bar."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from .report import digest, encoded

SCHEMA = "evoquant.intraday-snapshot-input/1"
REPORT = "evoquant.intraday-snapshot/1"
BAR = ("session", "symbol", "batch", "trade_time", "previous_close", "open", "high", "low", "last", "volume", "amount")
CN = timezone(timedelta(hours=8))
LIMIT = 60
MARKETS = ("SH", "SZ")


def _phase(as_of, calendar):
    now = as_of.astimezone(CN)
    d = now.date().isoformat()
    t = now.time()
    if d not in calendar:
        return "non_session", None, None
    start = time(9, 30)
    morning = time(11, 30)
    resume = time(13)
    close = time(15)

    def at(x):
        return datetime.combine(now.date(), x, tzinfo=CN)

    if t < start:
        return "before_open", None, None
    if t < morning:
        return "morning_open", now, at(start)
    if t < resume:
        return "lunch_break", at(morning), at(start)
    if t < close:
        return "afternoon_open", now, at(resume)
    return "after_close", at(close), at(resume)


def _exchange(symbol):
    return "SH" if symbol.startswith("60") else "SZ"


def _config(config):
    ms._fields(
        config,
        ("schema", "session", "as_of", "calendar", "scope", "dataset_kind", "source", "roster_source", "batches"),
    )
    if (
        config["schema"] != SCHEMA
        or config["scope"] != "mainboard"
        or config["dataset_kind"] not in ("declared_full", "sample", "synthetic")
    ):
        raise ValueError("unsupported intraday input contract")
    if not isinstance(config["source"], str) or not re.fullmatch(r"local:[A-Za-z0-9._-]{1,60}", config["source"]):
        raise ValueError("snapshot input must declare local authorized source")
    if (
        not isinstance(config["roster_source"], str)
        or not config["roster_source"].strip()
        or len(config["roster_source"]) > 300
    ):
        raise ValueError("dated roster provenance required")
    d = ms._day(config["session"])
    as_of = ms._stamp(config["as_of"])
    if as_of.astimezone(CN).date().isoformat() != d:
        raise ValueError("as_of must be on the declared local session date")
    c = config["calendar"]
    if not isinstance(c, list) or not 1 <= len(c) <= 366 or c != sorted({ms._day(x) for x in c}):
        raise ValueError("explicit sorted unique exchange calendar required")
    b = config["batches"]
    batches = {}
    if not isinstance(b, list) or len(b) != 2:
        raise ValueError("declare both mainboard exchange batch outcomes")
    for q in b:
        ms._fields(q, ("id", "status", "requested_at", "received_at"))
        k = q["id"]
        if k not in MARKETS or k in batches or q["status"] not in ("ok", "failed", "missing"):
            raise ValueError("invalid exchange batch")
        if q["status"] == "ok":
            rt, ct = ms._stamp(q["requested_at"]), ms._stamp(q["received_at"])
            if not rt <= ct <= as_of or rt.astimezone(CN).date().isoformat() != d:
                raise ValueError("invalid request/receipt timestamp")
            batches[k] = (rt, ct)
        else:
            if q["requested_at"] is not None or q["received_at"] is not None:
                raise ValueError("failed or missing batch timestamps must be null")
            batches[k] = None
    return d, as_of, c, batches


def _members(raw, session, as_of):
    members = {}
    for d, s, sector, status, known in ms._rows(raw, ms.ROSTER):
        ms._symbol(s)
        if d != session or s in members or len(members) >= ms.MAX_SYMBOLS or not ms._scope(s, "mainboard"):
            raise ValueError("invalid or duplicate snapshot roster member")
        if (
            not sector.strip()
            or len(sector) > 80
            or status not in ("normal", "st", "suspended", "inactive")
            or ms._stamp(known) > as_of
        ):
            raise ValueError("invalid or future snapshot roster evidence")
        members[s] = (sector, status)
    if not members:
        raise ValueError("missing dated roster")
    return members


def _observations(raw, session, as_of, batches, members, reference, phase_start):
    got = {}
    for d, s, batch, stamp, *prices in ms._rows(raw, BAR):
        if d != session or s not in members or s in got or batch != _exchange(s) or batches.get(batch) is None:
            raise ValueError("invalid, duplicate or wrong-batch snapshot symbol")
        stamp = ms._stamp(stamp)
        if stamp.astimezone(CN).date().isoformat() != session or stamp > batches[batch][1] or stamp > as_of:
            raise ValueError("snapshot source timestamp is not valid for its receipt/session")
        pre, op, hi, lo, last = (ms._num(v, positive=True) for v in prices[:5])
        vol, amount = (ms._num(v) for v in prices[5:])
        if not lo <= min(op, last) <= max(op, last) <= hi or vol <= 0 or amount <= 0:
            raise ValueError("inconsistent snapshot OHLC or volume/amount")
        fresh = (
            reference is not None and phase_start <= stamp <= reference and (reference - stamp).total_seconds() <= LIMIT
        )
        got[s] = {"source_time": stamp, "fresh": fresh, "last": last, "return": last / pre - 1}
    return got


def _unknown_sector(value):
    normalized = value.strip().lower()
    return normalized in ("unknown", "none", "nan", "n/a") or normalized.startswith("unknown-")


def _coverage(symbols, got):
    fresh = [got[s]["return"] for s in sorted(symbols) if s in got and got[s]["fresh"]]
    seen = sum(s in got for s in symbols)
    n = len(symbols)
    m = len(fresh)
    return {
        "expected": n,
        "observed": seen,
        "fresh": m,
        "stale": seen - m,
        "missing": n - seen,
        "coverage": round(m / n, 8) if n else 0.0,
        "breadth": {
            "positive": sum(x > 0 for x in fresh),
            "negative": sum(x < 0 for x in fresh),
            "unchanged": sum(x == 0 for x in fresh),
            "mean_observed_return": round(sum(fresh) / m, 8),
        }
        if n and m / n >= 0.95
        else None,
    }


def evaluate(config, roster_raw, snapshot_raw):
    d, as_of, calendar, batches = _config(config)
    phase, reference, start = _phase(as_of, calendar)
    members = _members(roster_raw, d, as_of)
    got = _observations(snapshot_raw, d, as_of, batches, members, reference, start)
    normal = {s for s, (_, status) in members.items() if status == "normal"}
    sectors = defaultdict(set)
    for s in normal:
        sectors[members[s][0]].add(s)
    total = _coverage(normal, got)
    exchanges = {e: _coverage({s for s in normal if _exchange(s) == e}, got) for e in MARKETS}
    sector_reports = {k: _coverage(v, got) for k, v in sorted(sectors.items())}
    stamps = [got[s]["source_time"] for s in normal if s in got and got[s]["fresh"]]
    receipts = [q[1] for q in batches.values() if q is not None]
    skew = (max(stamps) - min(stamps)).total_seconds() if stamps else None
    batch_skew = (max(receipts) - min(receipts)).total_seconds() if len(receipts) == 2 else None
    unknown = any(_unknown_sector(k) for k in sectors)
    quality = (
        config["dataset_kind"] == "declared_full"
        and total["expected"] >= 1000
        and total["coverage"] >= 0.95
        and all(x["coverage"] >= 0.95 for x in exchanges.values())
        and skew is not None
        and skew <= LIMIT
        and batch_skew is not None
        and batch_skew <= LIMIT
        and not unknown
    )
    if quality and phase in ("morning_open", "afternoon_open"):
        state = "live_display_snapshot"
    elif quality and phase in ("lunch_break", "after_close"):
        state = "nonlive_session_snapshot"
    else:
        state = "stale_or_incomplete"
    if not quality:
        total["breadth"] = None
        for x in exchanges.values():
            x["breadth"] = None
    # For sectors, require global timing/receipt integrity and known sector in addition to sector coverage.
    for k, x in sector_reports.items():
        if not quality or _unknown_sector(k):
            x["breadth"] = None
    return {
        "schema": REPORT,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "snapshot_sha256": digest(snapshot_raw),
        "session": d,
        "as_of": config["as_of"],
        "phase": phase,
        "state": state,
        "source_timestamp_skew_seconds": skew,
        "batch_receipt_skew_seconds": batch_skew,
        "both_batches_ok": len(receipts) == 2,
        "unknown_sector_present": unknown,
        "market": total,
        "exchanges": exchanges,
        "sectors": sector_reports,
        "finalized_daily_research_eligible": False,
        "intraday_model_validated": False,
        "model_tokens": 0,
        "model_calls": 0,
        "warning": "Display-only locally declared observations, no provider entitlement verification, final bars or trading.",
    }


def configure_parser(parser):
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    out = parser.add_mutually_exclusive_group(required=True)
    out.add_argument("--out", type=Path)
    out.add_argument("--verify", type=Path)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    result = evaluate(config, ms._read(args.roster, 4 << 20), ms._read(args.snapshots, 4 << 20))
    raw = encoded(result)
    if args.verify:
        if raw != ms._read(args.verify, 8 << 20):
            raise ValueError("intraday snapshot report mismatch")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as f:
            f.write(raw)
        print(json.dumps({"status": "AUDITED", "state": result["state"]}))
