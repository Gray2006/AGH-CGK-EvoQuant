"""Convert immutable closed A-share archive observations into learning input.

The first declared session is only the prior-close anchor. No intraday, missing,
ST, suspension, corporate-action discontinuity or unverified band is filled.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from pathlib import Path

from . import market_scan as ms
from .market import FIELDS, MarketProfile, parse_market
from .market_archive import MAX_DAYS, MarketArchive, _manifest, _validate_day
from .report import digest, encoded

SCHEMA = "evoquant.archive-learning-input/1"
MAX_ARCHIVE = 160 << 20
CENT = D("0.01")


def _tick(x):
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def convert(path: Path, sessions: list[str], as_of: str, profile: MarketProfile):
    """Return MarketData and a provenance receipt, without mutating the archive."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
        raise ValueError("bounded regular immutable market archive required")
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("close any writer and checkpoint the archive before learning")
    if (
        type(sessions) is not list
        or not 3 <= len(sessions) <= MAX_DAYS
        or sessions != sorted({ms._day(x) for x in sessions})
    ):
        raise ValueError("explicit increasing exchange calendar with prior anchor required")
    cutoff = ms._stamp(as_of)
    if cutoff > datetime.now(UTC):
        raise ValueError("as_of cannot be in the future")
    symbol = ms._symbol(profile.instrument)
    if not ms._scope(symbol, "mainboard") or profile.market != "CN_A" or profile.currency != "CNY":
        raise ValueError("only declared ordinary Shanghai/Shenzhen main-board instrument supported")
    rules = profile.values()
    if rules["quantity_step"] != 100 or rules["price_tick"] != CENT or profile.cash_release_sessions not in (0, 1):
        raise ValueError("declare main-board 100-share lot, cent tick and bounded cash settlement")
    archive = MarketArchive(path)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(FIELDS)
    previous = None
    capture_receipts = []
    upper_locked = lower_locked = 0
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15, isolation_level=None)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"archive", "captures"} <= names:
            raise ValueError("not an EVO immutable archive")
        config, _, index, _ = archive._load(db)
        if [d for d in index if sessions[0] <= d <= sessions[-1]] != sessions:
            raise ValueError("archive differs from declared calendar; missing capture")
        source_kind = "synthetic" if config["dataset_kind"] == "synthetic" else "user_declared"
        if profile.source_kind != source_kind or profile.data_source != config["source"]:
            raise ValueError("market profile source must match the declared archive provenance")
        for day in sessions:
            item = index[day]
            if ms._stamp(item["captured_at"]) > cutoff:
                raise ValueError("capture not yet available at requested as_of")
            roster, bars = db.execute("SELECT roster,bars FROM captures WHERE session=?", (day,)).fetchone()
            _validate_day(config, day, item["captured_at"], roster, bars)
            _, members, visible, _ = ms._load(
                _manifest(config, [day], item["captured_at"]), roster, bars, min_sessions=1
            )
            if members[day].get(symbol, (None, None))[1] != "normal" or symbol not in visible[day]:
                raise ValueError(f"{day}: target missing, suspended, abnormal or late; no silent gap")
            row = next(r for r in ms._rows(bars, ms.BARS) if r[1] == symbol)
            op, hi, lo, close = map(D, row[2:6])
            volume = D(row[6])
            if (
                any(_tick(x) != x or x <= 0 for x in (op, hi, lo, close))
                or volume != volume.to_integral_value()
                or volume <= 0
            ):
                raise ValueError(f"{day}: invalid cent-tick prices or share volume")
            capture_receipts.append(
                {
                    "session": day,
                    "capture_sha256": item["receipt"],
                    "captured_at": item["captured_at"],
                    "available_at": row[-1],
                }
            )
            if previous is not None:
                upper = max(_tick(previous * D("1.10")), previous + CENT)
                lower = min(_tick(previous * D("0.90")), previous - CENT)
                if (
                    not row[8]
                    or D(row[8]) != upper
                    or lower <= 0
                    or not lower <= lo <= min(op, close) <= max(op, close) <= hi <= upper
                ):
                    raise ValueError(
                        f"{day}: declared band or continuity mismatch; corporate actions/exception not reconciled"
                    )
                buy = op < upper
                sell = op > lower
                upper_locked += not buy
                lower_locked += not sell
                writer.writerow(
                    [
                        "CN_A",
                        symbol,
                        "CNY",
                        day,
                        day + "T01:30:00Z",
                        day + "T07:00:00Z",
                        str(op),
                        str(close),
                        str(volume),
                        1,
                        int(buy),
                        int(sell),
                        "bounded",
                        str(lower),
                        str(upper),
                    ]
                )
            previous = close
        db.commit()
    market = parse_market(output.getvalue().encode(), profile)
    receipt = {
        "schema": SCHEMA,
        "symbol": symbol,
        "dataset_kind": config["dataset_kind"],
        "source": config["source"],
        "roster_source": config["roster_source"],
        "anchor": sessions[0],
        "session": sessions[-1],
        "as_of": as_of,
        "learning_sessions": len(market.snapshot.bars),
        "captures": capture_receipts,
        "market_csv_sha256": digest(market.snapshot.raw),
        "profile_sha256": market.profile_sha256,
        "upper_open_blocked": upper_locked,
        "lower_open_blocked": lower_locked,
        "is_live_market_certification": False,
        "warning": "Declared completed archival observations, theoretical ordinary 10% price bands matched to declared archive upper. Opening-limit proxy only, no order depth or corporate action reconciliation; no missing data filled or live prediction.",
    }
    receipt["receipt_sha256"] = digest(encoded(receipt))
    return market, receipt
