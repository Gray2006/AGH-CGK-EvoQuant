"""Bounded local minute-bar delivery audit, not a live feed or strategy signal."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .report import digest, encoded
from .session_clock import ZONES, SessionClock, _stamp

INPUT = "evoquant.minute-feed-audit-input/1"
REPORT = "evoquant.minute-feed-audit/1"
MINUTE = timedelta(minutes=1)
MAX_BYTES = 16 << 20
MAX_SLOTS = 100_000
MAX_BATCHES = 10_000
MAX_ROWS = 150_000
MAX_SYMBOLS = 1000
MAX_REPORT = 2 << 20
HEX = re.compile(r"[0-9a-f]{64}\Z")
SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,47}\Z")
DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,8})?\Z")


def _json(raw):
    def pairs(xs):
        obj = {}
        for k, v in xs:
            if k in obj:
                raise ValueError("duplicate JSON key")
            obj[k] = v
        return obj

    def reject(s):
        raise ValueError(f"nonfinite JSON value: {s}")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)


def _fields(obj, names):
    if type(obj) is not dict or set(obj) != set(names):
        raise ValueError("unexpected minute feed contract fields")


def _read(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("expected bounded regular local file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("local file exceeds read bound")
    return raw


def _config(config, calendar_raw, batch_raw):
    _fields(
        config,
        (
            "schema",
            "market",
            "source",
            "dataset_kind",
            "roster_source",
            "roster_known_at",
            "symbols",
            "window_start",
            "as_of",
            "max_delivery_lag_seconds",
            "calendar_sha256",
            "batches_sha256",
        ),
    )
    if (
        config["schema"] != INPUT
        or type(config["market"]) is not str
        or config["market"] not in ZONES
        or config["dataset_kind"] not in ("sample", "synthetic", "declared_local_export")
    ):
        raise ValueError("unsupported local feed contract")
    if type(config["source"]) is not str or not re.fullmatch(r"local:[A-Za-z0-9._-]{1,60}", config["source"]):
        raise ValueError("declare a local authorized source identifier")
    roster = config["roster_source"]
    if type(roster) is not str or not roster.strip() or len(roster) > 300:
        raise ValueError("declare roster provenance")
    for key, raw in (("calendar_sha256", calendar_raw), ("batches_sha256", batch_raw)):
        if type(config[key]) is not str or not HEX.fullmatch(config[key]) or config[key] != digest(raw):
            raise ValueError("declared input SHA-256 mismatch")
    if len(calendar_raw) > 512 << 10 or len(batch_raw) > MAX_BYTES:
        raise ValueError("local input exceeds bound")
    symbols = config["symbols"]
    if (
        type(symbols) is not list
        or not 1 <= len(symbols) <= MAX_SYMBOLS
        or any(type(s) is not str or not SYMBOL.fullmatch(s) for s in symbols)
        or sorted(set(symbols)) != symbols
    ):
        raise ValueError("declare sorted unique bounded security identifiers")
    start, cutoff = _stamp(config["window_start"]), _stamp(config["as_of"])
    if start.second or start >= cutoff or cutoff - start > timedelta(days=31):
        raise ValueError("minute-aligned window start and bounded positive as_of required")
    lag = config["max_delivery_lag_seconds"]
    if type(lag) is not int or not 1 <= lag <= 3600:
        raise ValueError("delivery lag must be 1..3600 seconds")
    calendar = SessionClock.from_dict(_json(calendar_raw))
    if calendar.market != config["market"] or calendar.known_at > start or _stamp(config["roster_known_at"]) > start:
        raise ValueError("calendar and roster must be available by window start")
    zone = ZoneInfo(ZONES[calendar.market])
    if (
        not calendar.first_day
        <= start.astimezone(zone).date()
        <= (cutoff - timedelta(microseconds=1)).astimezone(zone).date()
        <= calendar.last_day
    ):
        raise ValueError("the entire audit window must be covered by the explicit calendar")
    return start, cutoff, timedelta(seconds=lag), calendar, symbols


def _expected(calendar, start, cutoff, symbols):
    minutes = []
    for _, intervals in calendar.sessions:
        for left, right in intervals:
            if right <= start or left >= cutoff:
                continue
            if left.second or right.second:
                raise ValueError("minute-feed audit requires minute-aligned covered trading intervals")
            current, last = max(left, start), min(right, cutoff)
            while current + MINUTE <= last:
                minutes.append(current)
                if len(minutes) * len(symbols) > MAX_SLOTS:
                    raise ValueError("declared minute-slot count exceeds bounded audit; split into smaller windows")
                current += MINUTE
    return minutes


def _price(value, *, volume=False):
    if type(value) is not str or not DECIMAL.fullmatch(value):
        raise ValueError("bounded nonnegative decimal strings required")
    n = Decimal(value)
    if not volume and n <= 0:
        raise ValueError("OHLC prices must be positive")
    return n


def _payload(row):
    _fields(row, ("symbol", "minute_start", "open", "high", "low", "close", "volume"))
    if type(row["symbol"]) is not str or not SYMBOL.fullmatch(row["symbol"]):
        raise ValueError("invalid security identifier")
    minute = _stamp(row["minute_start"])
    if minute.second:
        raise ValueError("minute_start must be minute aligned")
    op, hi, lo, cl = (_price(row[k]) for k in ("open", "high", "low", "close"))
    vol = _price(row["volume"], volume=True)
    if not lo <= min(op, cl) <= max(op, cl) <= hi:
        raise ValueError("inconsistent OHLC bounds")
    return row["symbol"], minute, (op, hi, lo, cl, vol)


def _core(config, calendar_raw, batch_raw):
    start, cutoff, lag, calendar, symbols = _config(config, calendar_raw, batch_raw)
    minutes = _expected(calendar, start, cutoff, symbols)
    minute_set, symbol_set = set(minutes), set(symbols)
    mature = {m for m in minutes if m + MINUTE + lag <= cutoff}
    # Each key records its first valid payload and receipt time; a conflicting payload invalidates the slot.
    first, conflicts = {}, set()
    count = Counter()
    last_seq, last_receipt = 0, start
    gap_examples = []
    if batch_raw and not batch_raw.endswith(b"\n"):
        raise ValueError("incomplete final JSONL line; preserve original bytes and retry after capture completion")
    for line in batch_raw[:-1].split(b"\n") if batch_raw else ():
        if not line or len(line) > 4 << 20:
            raise ValueError("empty or oversized batch line")
        count["batches"] += 1
        if count["batches"] > MAX_BATCHES:
            raise ValueError("too many batches")
        batch = _json(line)
        _fields(batch, ("seq", "status", "requested_at", "recorded_at", "rows"))
        seq = batch["seq"]
        if type(seq) is not int or not last_seq < seq <= 1_000_000_000:
            raise ValueError("batch sequences must be strictly increasing; duplicate or reordered batch IDs refused")
        if seq > last_seq + 1:
            count["sequence_missing"] += seq - last_seq - 1
            if len(gap_examples) < 100:
                gap_examples.append([last_seq + 1, seq - 1])
        requested, received = _stamp(batch["requested_at"]), _stamp(batch["recorded_at"])
        if not start <= requested <= received <= cutoff or received < last_receipt:
            raise ValueError("batch timestamps violate window, receipt order or causal availability")
        last_seq, last_receipt = seq, received
        rows = batch["rows"]
        if type(rows) is not list or batch["status"] not in ("ok", "failed"):
            raise ValueError("invalid batch status or rows")
        if batch["status"] == "failed":
            if rows:
                raise ValueError("failed batch cannot declare observations")
            count["failed_batches"] += 1
        elif not rows:
            count["empty_success_batches"] += 1
        count["rows"] += len(rows)
        if count["rows"] > MAX_ROWS:
            raise ValueError("too many observation rows")
        for row in rows:
            symbol, minute, value = _payload(row)
            if symbol not in symbol_set:
                count["undeclared_symbol_rows"] += 1
                continue
            if minute + MINUTE > received:
                count["premature_rows"] += 1
                continue
            if minute not in minute_set:
                count["outside_scheduled_window_rows"] += 1
                continue
            key = (symbol, minute)
            if received > minute + MINUTE + lag:
                count["late_rows"] += 1
            if value[-1] == 0:
                count["zero_volume_rows"] += 1
            prior = first.get(key)
            if prior is not None:
                if prior[0] == value:
                    count["duplicate_rows"] += 1
                else:
                    count["conflicting_rows"] += 1
                    conflicts.add(key)
                continue
            first[key] = (value, received)

    stats = {}
    examples = {
        k: [] for k in ("late_first_receipt_slots", "disputed_slots", "due_missing_slots", "pending_missing_slots")
    }

    def example(category, key, received=None):
        if len(examples[category]) < 100:
            record = {"symbol": key[0], "minute_start": key[1].isoformat().replace("+00:00", "Z")}
            if received is not None:
                record["first_recorded_at"] = received.isoformat().replace("+00:00", "Z")
            examples[category].append(record)

    for symbol in symbols:
        observed, timely, late, disputed, due_missing, pending_missing = 0, 0, 0, 0, 0, 0
        for minute in minutes:
            key = (symbol, minute)
            if key in conflicts:
                disputed += 1
                example("disputed_slots", key, first[key][1])
            elif key in first:
                observed += 1
                if first[key][1] <= minute + MINUTE + lag:
                    timely += 1
                else:
                    late += 1
                    example("late_first_receipt_slots", key, first[key][1])
            elif minute in mature:
                due_missing += 1
                example("due_missing_slots", key)
            else:
                pending_missing += 1
                example("pending_missing_slots", key)
        stats[symbol] = {
            "expected_slots": len(minutes),
            "usable_observed_slots": observed,
            "timely_slots": timely,
            "late_first_receipt_slots": late,
            "disputed_slots": disputed,
            "due_missing_slots": due_missing,
            "pending_missing_slots": pending_missing,
        }
    total = {k: sum(row[k] for row in stats.values()) for k in next(iter(stats.values()))}
    expected = total["expected_slots"]
    due = len(mature) * len(symbols)
    errors = []
    for key in (
        "sequence_missing",
        "failed_batches",
        "empty_success_batches",
        "undeclared_symbol_rows",
        "premature_rows",
        "outside_scheduled_window_rows",
        "conflicting_rows",
    ):
        if count[key]:
            errors.append(key)
    for key in ("late_first_receipt_slots", "disputed_slots", "due_missing_slots"):
        if total[key]:
            errors.append(key)
    if errors:
        status = "incomplete_or_disputed"
    elif not expected:
        status = "no_closed_minutes"
    elif total["pending_missing_slots"]:
        status = "awaiting_receipts"
    else:
        status = "complete_declared_window"
    return {
        "manifest_sha256": digest(encoded(config)),
        "fixed_config_sha256": digest(
            encoded({k: v for k, v in config.items() if k not in ("as_of", "batches_sha256")})
        ),
        "calendar_sha256": digest(calendar_raw),
        "batch_file_sha256": digest(batch_raw),
        "batch_file_bytes": len(batch_raw),
        "market": config["market"],
        "dataset_kind": config["dataset_kind"],
        "source": config["source"],
        "window_start": config["window_start"],
        "as_of": config["as_of"],
        "calendar_state_at_cutoff": calendar.state(cutoff),
        "last_batch_seq": last_seq,
        "sequence_gap_examples": gap_examples,
        "batch_counts": {
            k: count[k]
            for k in (
                "batches",
                "sequence_missing",
                "failed_batches",
                "empty_success_batches",
                "rows",
                "undeclared_symbol_rows",
                "premature_rows",
                "outside_scheduled_window_rows",
                "duplicate_rows",
                "conflicting_rows",
                "late_rows",
                "zero_volume_rows",
            )
        },
        "totals": {
            **total,
            "mature_slots": due,
            "timely_coverage": round(total["timely_slots"] / expected, 8) if expected else None,
            "usable_coverage": round(total["usable_observed_slots"] / expected, 8) if expected else None,
        },
        "by_symbol": stats,
        "slot_issue_examples": examples,
        "status": status,
        "blockers": errors,
        "declared_window_complete": status == "complete_declared_window",
        "provider_access_verified": False,
        "full_market_verified": False,
        "live_feed_verified": False,
        "research_or_trading_eligible": False,
        "warning": "Declared local sample only; neither an authenticated venue feed nor proof of market-wide coverage, "
        "final daily bars, strategy validity, tradable prices or live execution. Explicit zero-volume bars are not fills. "
        "Unobserved sequence tails cannot be inferred. No network calls, models or trading.",
    }


def audit(config, calendar_raw, batch_raw, *, prior=None):
    current = _core(config, calendar_raw, batch_raw)
    checkpoint = None
    if prior is not None:
        _fields(prior, ("schema", "audit", "checkpoint"))
        if prior["schema"] != REPORT or type(prior["audit"]) is not dict:
            raise ValueError("invalid prior receipt")
        old = prior["audit"]
        length = old.get("batch_file_bytes")
        if type(length) is not int or not 0 <= length <= len(batch_raw):
            raise ValueError("prior batch prefix is truncated")
        prefix = batch_raw[:length]
        if (
            old.get("fixed_config_sha256") != current["fixed_config_sha256"]
            or digest(prefix) != old.get("batch_file_sha256")
            or _stamp(old.get("as_of")) >= _stamp(config["as_of"])
        ):
            raise ValueError("prior receipt fixed config, append-only bytes or increasing cutoff violated")
        prior_config = {**config, "as_of": old["as_of"], "batches_sha256": digest(prefix)}
        if encoded(_core(prior_config, calendar_raw, prefix)) != encoded(old):
            raise ValueError("prior receipt does not recompute exactly")
        # A new row cannot be retrospectively inserted into the already-audited cutoff.
        suffix = batch_raw[length:]
        for line in suffix[:-1].split(b"\n") if suffix else ():
            if _stamp(_json(line)["recorded_at"]) <= _stamp(old["as_of"]):
                raise ValueError("new batch recording cannot predate or equal prior cutoff")
        checkpoint = {
            "prior_audit_sha256": digest(encoded(old)),
            "prior_batch_prefix_bytes": length,
            "prefix_verified": True,
            "prior_as_of": old["as_of"],
            "warning": "Retain the prior receipt independently. SHA-256 is not a signature; this verifies only the supplied prior audit.",
        }
    return {"schema": REPORT, "audit": current, "checkpoint": checkpoint}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--calendar", type=Path, required=True)
    parser.add_argument("--batches", type=Path, required=True)
    parser.add_argument("--prior", type=Path)
    out = parser.add_mutually_exclusive_group(required=True)
    out.add_argument("--out", type=Path)
    out.add_argument("--verify", type=Path)
    args = parser.parse_args(argv)
    try:
        result = audit(
            _json(_read(args.manifest, 128 << 10)),
            _read(args.calendar, 512 << 10),
            _read(args.batches, MAX_BYTES),
            prior=_json(_read(args.prior, MAX_REPORT)) if args.prior else None,
        )
        raw = encoded(result)
        if len(raw) > MAX_REPORT:
            raise ValueError("report exceeds size limit")
        if args.verify:
            if raw != _read(args.verify, MAX_REPORT):
                raise ValueError("minute feed report mismatch")
            print("VERIFIED")
        else:
            with args.out.open("xb") as stream:
                stream.write(raw)
            print(json.dumps({"status": result["audit"]["status"], "report": str(args.out)}))
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError, ZoneInfoNotFoundError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
