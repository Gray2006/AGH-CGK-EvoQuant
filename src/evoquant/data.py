"""Explicit, immutable daily quote snapshots. No external market-data access."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

FIELDS = ("date", "open", "close", "volume", "tradable")


def number(value: str, *, name: str) -> Decimal:
    if not isinstance(value, str) or len(value) > 40 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError(f"{name}: expected an unsigned decimal string")
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name}: invalid decimal") from exc
    if not result.is_finite() or result < 0 or result > Decimal(10**12):
        raise ValueError(f"{name}: must be finite and in [0, 1e12]")
    if result.as_tuple().exponent < -8:
        raise ValueError(f"{name}: more than eight decimal places")
    return result


@dataclass(frozen=True)
class Bar:
    day: date
    open: Decimal
    close: Decimal
    volume: int
    tradable: bool


@dataclass(frozen=True)
class Snapshot:
    bars: tuple[Bar, ...]
    sha256: str
    raw: bytes


def parse(raw: bytes) -> Snapshot:
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError("CSV exceeds 32 MiB")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("CSV header must be date,open,close,volume,tradable exactly")
        bars: list[Bar] = []
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None or v == "" for v in row.values()):
                raise ValueError(f"line {line}: missing/extra field")
            day = date.fromisoformat(row["date"])
            if day.isoformat() != row["date"] or (bars and day <= bars[-1].day):
                raise ValueError(f"line {line}: dates must be unique, ISO and increasing")
            opening = number(row["open"], name="open")
            closing = number(row["close"], name="close")
            if opening < Decimal("0.01") or closing < Decimal("0.01"):
                raise ValueError(f"line {line}: observed prices must be at least one cent")
            if row["tradable"] not in {"0", "1"}:
                raise ValueError(f"line {line}: tradable must be 0 or 1")
            if not row["volume"].isascii() or not row["volume"].isdigit() or len(row["volume"]) > 13:
                raise ValueError(f"line {line}: invalid integer volume")
            volume = int(row["volume"])
            tradable = row["tradable"] == "1"
            if volume > 10**12 or (tradable and volume == 0) or (not tradable and volume != 0):
                raise ValueError(f"line {line}: inconsistent volume/tradable")
            if not tradable and (opening != closing or (bars and closing != bars[-1].close)):
                raise ValueError(f"line {line}: halted session must carry previous close")
            bars.append(Bar(day, opening, closing, volume, tradable))
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("invalid UTF-8 CSV") from exc
    if not 2 <= len(bars) <= 20_000:
        raise ValueError("expected 2 to 20000 sessions")
    return Snapshot(tuple(bars), hashlib.sha256(raw).hexdigest(), raw)


def load(path: Path) -> Snapshot:
    with path.open("rb") as stream:
        return parse(stream.read(32 * 1024 * 1024 + 1))


def synthetic() -> Snapshot:
    """Fixed artificial prices with up/down regimes; not one security's history."""
    rows = [",".join(FIELDS)]
    previous = Decimal(100)
    day = date(2020, 1, 2)
    for i in range(240):
        while day.weekday() > 4:
            day += timedelta(days=1)
        opening = previous
        drift = (3, -4, 2, -2)[(i // 30) % 4]
        closing = opening + Decimal(drift + (i % 5 - 2)) / 10
        rows.append(f"{day},{opening},{closing},100000,1")
        previous = closing
        day += timedelta(days=1)
    return parse(("\n".join(rows) + "\n").encode())
