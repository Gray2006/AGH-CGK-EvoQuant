"""Explicit local business-session *reference* audit; never runs the arena/model.

Calendar digest pins caller-reviewed dates and source, not issuer authenticity.
Finalization proxy binds actual dated observations to the next open session.
"""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from .financial_cognition import _constant, _exact, _identifier, _pairs, _sha, evaluate
from .report import digest, encoded
from .shadow_independence import _check_identity, _matches, economic_identity
from .shadow_registry import _conflicts

SCHEMA = "evoquant.business-session-calendar/1"
OUTPUT = "evoquant.shadow-calendar-audit/1"
TABLE = "reference_calendar_events"
MAX_DAYS = 15000
MAX_EVENTS = 256  # small reference-only review ledger; bounded pairwise replay


def _day(raw):
    if type(raw) is not str:
        raise ValueError("canonical calendar date required")
    result = date.fromisoformat(raw)
    if raw != result.isoformat():
        raise ValueError("canonical calendar date required")
    return result


def _timestamp(day):
    return datetime.combine(day, time(23, 59, 59), UTC).isoformat()


def read_calendar(path, expected_sha):
    _sha(expected_sha)
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("regular local business calendar required")
    with path.open("rb") as f:
        raw = f.read((1 << 20) + 1)
    if len(raw) > 1 << 20 or digest(raw) != expected_sha:
        raise ValueError("business calendar digest mismatch or size bound")
    calendar = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
    _exact(calendar, "schema source timezone start end closed_weekdays availability observation_start observation_end")
    if (
        calendar["schema"] != SCHEMA
        or calendar["timezone"] != "UTC"
        or calendar["availability"] != "next_open_session_utc_day_end"
    ):
        raise ValueError("unsupported business calendar/timezone/availability")
    source = calendar["source"]
    if type(source) is not str or not source.startswith("https://") or not 9 < len(source) <= 512:
        raise ValueError("explicit HTTPS calendar source reference required")
    start, end = _day(calendar["start"]), _day(calendar["end"])
    span = (end - start).days + 1
    if not 20 <= span <= MAX_DAYS:
        raise ValueError("calendar range out of bounds")
    closed = calendar["closed_weekdays"]
    if type(closed) is not list or len(closed) > span:
        raise ValueError("invalid holiday list")
    holidays = [_day(d) for d in closed]
    if holidays != sorted(set(holidays)) or any(not start <= d <= end or d.weekday() >= 5 for d in holidays):
        raise ValueError("invalid or unordered closed weekday")
    closed_set = set(holidays)
    days = [start + timedelta(days=i) for i in range(span)]
    sessions = [d for d in days if d.weekday() < 5 and d not in closed_set]
    lo, hi = _day(calendar["observation_start"]), _day(calendar["observation_end"])
    if lo not in sessions or hi not in sessions or lo > hi:
        raise ValueError("pinned observation bounds must be declared sessions")
    return calendar, sessions


def _validate(data, path, expected_sha):
    _exact(data, "schema cognition source bars train_size")
    if data["schema"] != "evoquant.financial-shadow-input/1":
        raise ValueError("invalid reference shadow input")
    reference = evaluate(data["cognition"])
    req = reference["request"]
    if req["phase"] != "monitor" or req["horizon_minutes"] != 1440:
        raise ValueError("calendar audit requires monitor, one-session reference horizon")
    source = _identifier(data["source"])
    bars, split = data["bars"], data["train_size"]
    if type(bars) is not list or type(split) is not int or not 10 <= split <= len(bars) - 8 or len(bars) > 10000:
        raise ValueError("reference shadow size/split outside bounds")
    cal, sessions = read_calendar(path, expected_sha)
    for row in bars:
        _exact(row, "at available_at close")
    stamps = [_timestamp(d) for d in sessions]
    by_stamp = {s: i for i, s in enumerate(stamps)}
    if type(bars[0]["at"]) is not str or bars[0]["at"] not in by_stamp:
        raise ValueError("first observation is not a declared UTC session day-end")
    first = by_stamp[_timestamp(_day(cal["observation_start"]))]
    stop = by_stamp[_timestamp(_day(cal["observation_end"]))] + 1
    if stop - first != len(bars):
        raise ValueError("observation count does not match pinned calendar window")
    if stop + 1 >= len(sessions):
        raise ValueError("calendar lacks known finalization/maturity session")
    for i, row in enumerate(bars, first):
        if row["at"] != stamps[i] or row["available_at"] != stamps[i + 1]:
            raise ValueError("missing/extra/reordered session or invalid finalization timestamp")
    if req["as_of"] != stamps[stop] or req["matures_at"] != stamps[stop + 1]:
        # Last observed session is stop-1; finalized at stop, next event finalized at stop+1.
        raise ValueError("as-of/maturity not bound to declared finalization sessions")
    identity = economic_identity(data)
    _check_identity(identity)
    return {
        "schema": OUTPUT,
        "input_sha256": digest(encoded(data)),
        "calendar_sha256": expected_sha,
        "calendar_source": cal["source"],
        "calendar_timezone": "UTC",
        "availability": cal["availability"],
        "source": source,
        "request": req,
        "dataset_kind": reference["dataset_kind"],
        "count": len(bars),
        "train_size": split,
        "bounds": [bars[k]["at"] for k in (0, split - 1, -1)],
        "identity": identity,
        "source_verified": False,
        "independence_verified": False,
        "reference_only": True,
        "model_calls": 0,
        "training_allowed": False,
        "automatic_deployment": False,
        "execution_enabled": False,
        "decision": "reference_audit_only",
    }


def _scope(report):
    return (report["dataset_kind"], report["request"]["market"], report["request"]["instrument"].casefold())


def _duplicates(report, prior):
    # Exact economic identity across declared aliases/calendars; overlap within same instrument.
    flags = set(_matches(report["identity"], prior["identity"]))
    if _scope(report) == _scope(prior):
        flags.update(_conflicts(report["bounds"], prior["bounds"]))
    return flags


def _events(db):
    if db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] > MAX_EVENTS:
        raise ValueError("reference calendar registry exceeds bound")
    parent = None
    seen = []
    for seq, payload, checksum in db.execute(f"SELECT seq,payload,checksum FROM {TABLE} ORDER BY seq"):
        if digest(payload.encode()) != checksum:
            raise ValueError("reference audit checksum mismatch")
        event = json.loads(payload)
        _exact(event, "seq parent report")
        report = event["report"]
        if event["seq"] != len(seen) + 1 or seq != event["seq"] or event["parent"] != parent:
            raise ValueError("reference audit chain mismatch")
        if (
            report.get("schema") != OUTPUT
            or report.get("reference_only") is not True
            or any(
                report.get(k) is not False
                for k in (
                    "training_allowed",
                    "automatic_deployment",
                    "execution_enabled",
                    "source_verified",
                    "independence_verified",
                )
            )
        ):
            raise ValueError("reference audit safety mismatch")
        _check_identity(report["identity"])
        _sha(report["calendar_sha256"])
        _sha(report["input_sha256"])
        if any(_duplicates(report, other) for other in seen):
            raise ValueError("duplicate evidence in reference audit history")
        seen.append(report)
        parent = checksum
        yield report, parent


def register_reference(data, path, expected_sha, ledger):
    report = _validate(data, path, expected_sha)
    ledger = Path(ledger)
    if ledger.is_symlink() or (ledger.exists() and not ledger.is_file()):
        raise ValueError("regular local reference audit ledger required")
    with closing(sqlite3.connect(ledger, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # Separate ledger is mandatory: never place reference evidence into a model registry.
        tables = {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - {TABLE}:
            raise ValueError("reference calendar requires dedicated audit-only ledger")
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {TABLE} (seq INTEGER PRIMARY KEY,payload TEXT NOT NULL,checksum TEXT NOT NULL)"
        )
        parent = None
        count = 0
        previous = None
        reasons = set()
        for prior, parent in _events(db):
            count += 1
            if prior == report:
                previous = report
            else:
                reasons.update(_duplicates(report, prior))
        if previous is not None:
            return {**previous, "receipt_id": digest(encoded(previous))}
        if reasons:
            raise ValueError("duplicate reference evidence: " + ",".join(sorted(reasons)))
        if count >= MAX_EVENTS:
            raise ValueError("reference calendar registry exceeds bound")
        event = encoded({"seq": count + 1, "parent": parent, "report": report})
        db.execute(f"INSERT INTO {TABLE} VALUES (?,?,?)", (count + 1, event.decode(), digest(event)))
    return {**report, "receipt_id": digest(encoded(report))}
