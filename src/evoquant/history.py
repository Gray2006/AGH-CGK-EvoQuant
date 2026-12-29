"""Content-addressed, point-in-time daily history imports."""

import csv
import io
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from .data import number
from .market import FIELDS, MarketProfile, _utc, load_profile, parse_market
from .report import digest, encoded

HISTORY_FIELDS = (*FIELDS, "high", "low", "available_at")


class HistorySource(Protocol):
    """Adapters supply canonical unadjusted daily history and a dataset revision label."""

    label: str

    def read(self) -> bytes: ...


def _build(raw: bytes, profile: MarketProfile, source: str, as_of: str):
    cutoff = _utc(as_of)
    tick = profile.values()["price_tick"]
    if not isinstance(source, str) or not source.strip() or len(source) > 200:
        raise ValueError("expected dataset source and revision")
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError("history exceeds 32 MiB")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(FIELDS)
    previous = None
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, [])) != HISTORY_FIELDS:
            raise ValueError("expected market CSV plus high,low,available_at")
        for line, values in enumerate(reader, 2):
            if len(values) != len(HISTORY_FIELDS) or line > 20001:
                raise ValueError(f"line {line}: invalid width or too many sessions")
            row = dict(zip(HISTORY_FIELDS, values))
            available = _utc(row["available_at"])
            if not _utc(row["close_at"]) <= available <= cutoff:
                raise ValueError(f"line {line}: unavailable at cutoff or published before close")
            if previous is not None and previous >= _utc(row["open_at"]):
                raise ValueError(f"line {line}: previous bar unavailable before open")
            previous = available
            low, high, opening, closing = (number(row[k], name=k) for k in ("low", "high", "open", "close"))
            if not (0 < low <= min(opening, closing) <= max(opening, closing) <= high):
                raise ValueError(f"line {line}: inconsistent OHLC")
            if low % tick or high % tick:
                raise ValueError(f"line {line}: off-tick high or low")
            if row["tradable"] == "0" and high != low:
                raise ValueError(f"line {line}: halted session has price range")
            writer.writerow(values[:-3])
    except csv.Error as exc:
        raise ValueError("malformed history CSV") from exc
    market = output.getvalue().encode()
    data = parse_market(market, profile)
    bars = data.snapshot.bars
    manifest = {
        "schema": "evoquant.history/1",
        "source": source,
        "as_of": as_of,
        "market": profile.market,
        "instrument": profile.instrument,
        "sessions": len(bars),
        "first": str(bars[0].day),
        "last": str(bars[-1].day),
        "history_sha256": digest(raw),
        "market_sha256": digest(market),
        "profile_sha256": data.profile_sha256,
    }
    return manifest, market


def verify_history(folder: Path) -> dict:
    for name, limit in (("manifest.json", 65536), ("market.csv", 32 << 20), ("history.csv", 32 << 20)):
        path = folder / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > limit:
            raise ValueError(f"invalid cache file: {name}")
    manifest = json.loads((folder / "manifest.json").read_bytes())
    profile = load_profile(folder / "profile.json")
    expected, market = _build((folder / "history.csv").read_bytes(), profile, manifest["source"], manifest["as_of"])
    if digest(encoded(expected)) != folder.name or encoded(expected) != encoded(manifest):
        raise ValueError("history manifest mismatch")
    if (folder / "market.csv").read_bytes() != market:
        raise ValueError("market projection mismatch")
    return expected


def import_history(source: HistorySource, profile: MarketProfile, as_of: str, cache: Path) -> Path:
    raw = source.read()
    manifest, market = _build(raw, profile, source.label, as_of)
    folder = cache / digest(encoded(manifest))
    cache.mkdir(parents=True, exist_ok=True)
    if not folder.exists():
        with TemporaryDirectory(dir=cache) as temp:
            stage = Path(temp) / "snapshot"
            stage.mkdir()
            for name, content in {
                "history.csv": raw,
                "market.csv": market,
                "profile.json": encoded(asdict(profile)),
                "manifest.json": encoded(manifest),
            }.items():
                (stage / name).write_bytes(content)
            try:
                stage.rename(folder)
            except OSError:
                if not folder.exists():
                    raise
    verify_history(folder)
    return folder


@dataclass
class CSVSource:
    label: str
    path: Path

    def read(self) -> bytes:
        if not self.path.is_file() or self.path.is_symlink() or self.path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("expected regular history CSV <=32 MiB")
        return self.path.read_bytes()


def verify_calendar(folder: Path, calendar: Path) -> dict:
    """Compare the complete snapshot with an independently supplied session list."""
    if not calendar.is_file() or calendar.is_symlink() or calendar.stat().st_size > 32 << 20:
        raise ValueError("expected regular calendar CSV <=32 MiB")
    raw = calendar.read_bytes()
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, [])) != FIELDS[:6]:
            raise ValueError("expected market,instrument,currency,date,open_at,close_at")
        with (folder / "market.csv").open(encoding="utf-8", newline="") as stream:
            actual = csv.reader(stream)
            next(actual)
            for row in actual:
                expected = next(reader, None)
                if expected != row[:6]:
                    raise ValueError(f"calendar mismatch at {row[3]}: expected {expected}, observed {row[:6]}")
            if next(reader, None) is not None:
                raise ValueError("missing trailing session in history")
    except csv.Error as exc:
        raise ValueError("invalid calendar CSV") from exc
    return {"calendar_sha256": digest(raw), "snapshot": folder.name}
