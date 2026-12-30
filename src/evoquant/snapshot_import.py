"""Normalize a local already-authorized documented rt_k export; never fetch market data."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from pathlib import Path

from . import intraday_snapshot as snap
from . import market_rank_audit as ra
from . import market_scan as ms
from .report import digest, encoded

SCHEMA = "evoquant.snapshot-import/1"
VENDOR = ("ts_code", "pre_close", "open", "high", "low", "close", "vol", "amount", "trade_time")
MAX_VENDOR = 4 << 20
FILES = ("snapshots.csv", "snapshot-report.json", "receipt.json")


def _timestamp(value, mode):
    if mode == "utc":
        return ms._stamp(value).isoformat().replace("+00:00", "Z")
    if mode != "china-local" or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        raise ValueError("explicit full exchange timestamp and authorized timezone format required")
    local = datetime.fromisoformat(value).replace(tzinfo=snap.CN)
    from datetime import UTC

    return local.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _instrument(code):
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
        raise ValueError("invalid documented exchange-suffixed code")
    symbol, exch = code.split(".")
    ms._symbol(symbol)
    if symbol.startswith("60"):
        expected = "SH"
    elif symbol.startswith(("00", "30")):
        expected = "SZ"
    elif symbol.startswith("68"):
        expected = "SH"
    else:
        expected = "BJ"
    if exch != expected:
        raise ValueError("vendor exchange suffix inconsistent with security scope")
    return symbol, exch


def normalize(config, roster_raw, vendor_raw, mode):
    if mode not in ("utc", "china-local"):
        raise ValueError("unsupported explicit timestamp mode")
    session, as_of, _, _ = snap._config(config)
    members = snap._members(roster_raw, session, as_of)
    if len(vendor_raw) > MAX_VENDOR:
        raise ValueError("bounded vendor snapshot required")
    target = io.StringIO(newline="")
    w = csv.writer(target, lineterminator="\n")
    w.writerow(snap.BAR)
    seen = set()
    rows = []
    excluded = 0
    for n, row in enumerate(ms._rows(vendor_raw, VENDOR), 1):
        if n > 12000:
            raise ValueError("vendor snapshot exceeds declared two-batch row bound")
        code, pre, op, hi, lo, last, volume, amount, stamp = row
        if code in seen:
            raise ValueError("duplicate provider security")
        seen.add(code)
        symbol, exch = _instrument(code)
        if not ms._scope(symbol, "mainboard"):
            excluded += 1
            continue
        if symbol not in members:
            raise ValueError("provider mainboard security not present in the dated roster")
        rows.append([session, symbol, exch, _timestamp(stamp, mode), pre, op, hi, lo, last, volume, amount])
    w.writerows(sorted(rows, key=lambda x: (x[2], x[1])))
    canonical = target.getvalue().encode()
    report = snap.evaluate(config, roster_raw, canonical)
    report_raw = encoded(report)
    receipt = {
        "schema": SCHEMA,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "vendor_sha256": digest(vendor_raw),
        "normalized_sha256": digest(canonical),
        "snapshot_report_sha256": digest(report_raw),
        "timestamp_mode": mode,
        "normalized_rows": len(rows),
        "excluded_other_market_rows": excluded,
        "state": report["state"],
        "finalized_daily_research_eligible": False,
        "provider_access_verified": False,
        "warning": "Local authorized export normalization only. No provider connection, entitlement or live coverage verification.",
    }
    return dict(zip(FILES, (canonical, report_raw, encoded(receipt)), strict=True))


def configure_parser(parser):
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--timestamp-mode", choices=("china-local", "utc"), required=True)
    out = parser.add_mutually_exclusive_group(required=True)
    out.add_argument("--out", type=Path)
    out.add_argument("--verify", type=Path)


def run_cli(args):
    cfg = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    blobs = normalize(cfg, ms._read(args.roster, 4 << 20), ms._read(args.vendor, MAX_VENDOR), args.timestamp_mode)
    if args.verify:
        path = Path(args.verify)
        if path.is_symlink() or not path.is_dir() or {x.name for x in path.iterdir()} != set(FILES):
            raise ValueError("expected exact snapshot import directory")
        if any(ms._read(path / k, 8 << 20) != v for k, v in blobs.items()):
            raise ValueError("snapshot import report mismatch")
        print("VERIFIED")
    else:
        path = Path(args.out)
        path.mkdir(exist_ok=False)
        for k, v in blobs.items():
            with (path / k).open("xb") as f:
                f.write(v)
        print(json.dumps({"status": "NORMALIZED", "state": json.loads(blobs["receipt.json"])["state"]}))
