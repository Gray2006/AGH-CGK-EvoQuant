"""Strict local vendor CSV mapping; explicit date, availability and volume units.

No provider-specific network access. Accepts user-authorized exports from
a market client or data service; never stamps an undated quote as today's close.
"""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, localcontext

from . import market_scan as scan
from .report import digest, encoded

MAPPING = "evoquant.market-vendor-map/1"
KEYS = ("session", "symbol", "open", "high", "low", "close", "volume", "amount", "upper_price", "available_at")
MISSING = {"", "-", "--", "nan", "none", "null", "n/a"}


def _decimal(value, scale=1):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?\d{1,2})?", value) or len(value) > 30:
        raise ValueError("invalid vendor decimal")
    with localcontext() as ctx:
        ctx.prec = 50
        n = Decimal(value) * scale
        if n <= 0 or n > Decimal("1e15") or max(0, -n.normalize().as_tuple().exponent) > 8:
            raise ValueError("vendor decimal outside scanner bounds")
        return format(n.normalize(), "f")


def _symbol(value):
    text = value.strip().lower()
    if text.startswith(("sh", "sz", "bj")):
        prefix, text = text[:2], text[2:]
        if (prefix == "sh" and not text.startswith("6") or prefix == "sz" and not text.startswith(("00", "30"))
                or prefix == "bj" and not text.startswith(("4", "8", "92"))):
            raise ValueError("vendor exchange/code mismatch")
    return scan._symbol(text)


def normalize(day, vendor_raw, mapping):
    scan._day(day)
    scan._fields(mapping, ("schema", "columns", "volume_unit", "amount_unit"))
    if mapping["schema"] != MAPPING or mapping["volume_unit"] not in ("shares", "lots100") or mapping["amount_unit"] not in (
        "yuan", "thousand_yuan"
    ):
        raise ValueError("explicit vendor unit mapping required")
    cols = mapping["columns"]
    scan._fields(cols, KEYS)
    names = [cols[k] for k in KEYS if k != "upper_price" or cols[k] is not None]
    if any(type(n) is not str or not n.strip() or len(n) > 100 for n in names) or len(names) != len(set(names)):
        raise ValueError("unique mapped vendor columns required")
    if len(vendor_raw) > 16 << 20:
        raise ValueError("one vendor snapshot exceeds 16 MiB")
    reader = csv.DictReader(io.StringIO(vendor_raw.decode("utf-8-sig"), newline=""), strict=True)
    if reader.fieldnames is None or len(reader.fieldnames) != len(set(reader.fieldnames)) or not set(names) <= set(reader.fieldnames):
        raise ValueError("vendor headers missing or duplicate")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(scan.BARS)
    seen, skipped = set(), 0
    for row in reader:
        if None in row or any(v is None for v in row.values()) or len(seen) >= scan.MAX_SYMBOLS:
            raise ValueError("invalid vendor row width or count")
        values = {k: row[cols[k]].strip() if cols[k] is not None else "" for k in KEYS}
        sym = _symbol(values["symbol"])
        if sym in seen or values["session"] != day:
            raise ValueError("duplicate or misdated vendor quote")
        seen.add(sym)
        scan._stamp(values["available_at"])
        if any(values[k].lower() in MISSING for k in ("open", "high", "low", "close", "volume", "amount")):
            skipped += 1
            continue
        # Zero is an unavailable/halted observation, never a zero price or
        # an executable zero-volume normal session. Coverage exposes the loss.
        if any(re.fullmatch(r"0+(?:\.0+)?(?:[eE][+-]?\d{1,2})?", values[k])
               for k in ("open", "high", "low", "close", "volume", "amount")):
            skipped += 1
            continue
        prices = [_decimal(values[k]) for k in ("open", "high", "low", "close")]
        volume = _decimal(values["volume"], 100 if mapping["volume_unit"] == "lots100" else 1)
        if Decimal(volume) != Decimal(volume).to_integral_value():
            raise ValueError("A-share volume must normalize to integer shares")
        amount = _decimal(values["amount"], 1000 if mapping["amount_unit"] == "thousand_yuan" else 1)
        upper = "" if values["upper_price"].lower() in MISSING else _decimal(values["upper_price"])
        writer.writerow((day, sym, *prices, volume, amount, upper, values["available_at"]))
    evidence = {"kind": "vendor_csv", "vendor_sha256": digest(vendor_raw), "mapping_sha256": digest(encoded(mapping)),
                "skipped_missing_quotes": skipped}
    return output.getvalue().encode(), evidence
