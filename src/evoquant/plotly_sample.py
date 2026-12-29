"""Opt-in historical sample, limited to a fixed US session calendar."""

import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from .data import number
from .history import HISTORY_FIELDS, import_history
from .market import MarketProfile
from .report import digest

URL = "https://raw.githubusercontent.com/plotly/datasets/master/finance-charts-apple.csv"
SHA = "24c7604edfd5afe862ddb9f9535e2fd7351f43711bfc442bca52055e15e37bcd"
PROFILE = MarketProfile(
    market="US_EQUITY",
    instrument="AAPL",
    currency="USD",
    profile_id="aapl-example-20150304-v1",
    source_kind="user_declared",
    data_source=URL,
    rule_source="Simulation only: regular hours, both sides, no bands, $1 fee, T+3 cash, available 1h after close",
    effective_from="2015-03-02",
    effective_to="2015-04-30",
    quantity_step="1",
    price_tick="0.01",
    min_order_value="1",
    fixed_fee="1",
    buy_fee_bps="0",
    sell_fee_bps="0",
    cash_release_sessions=3,
    annual_sessions=252,
)


def sessions():
    """Only March and April 2015. Good Friday closed, DST began March 8."""
    day = date.fromisoformat(PROFILE.effective_from)
    while day <= date.fromisoformat(PROFILE.effective_to):
        if day.weekday() < 5 and day != date(2015, 4, 3):
            opening = 14 if day < date(2015, 3, 8) else 13
            yield str(day), f"{day}T{opening}:30:00Z", f"{day}T{opening + 7}:00:00Z", f"{day}T{opening + 8}:00:00Z"
        day += timedelta(days=1)


def cents(value: str) -> str:
    price = number(value, name="AAPL price")
    rounded = price.quantize(Decimal("0.01"))
    if abs(price - rounded) > Decimal("0.00001"):
        raise ValueError("unexpected sub-cent price")
    return str(rounded)


def convert(raw: bytes) -> bytes:
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    rows = (r for r in reader if PROFILE.effective_from <= r["Date"] <= PROFILE.effective_to)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(HISTORY_FIELDS)
    for row, (day, start, end, available) in zip(rows, sessions(), strict=True):
        if row["Date"] != day:
            raise ValueError(f"expected AAPL session {day}")
        op, close, high, low = (cents(row["AAPL." + key]) for key in ("Open", "Close", "High", "Low"))
        writer.writerow(
            [
                PROFILE.market,
                PROFILE.instrument,
                PROFILE.currency,
                day,
                start,
                end,
                op,
                close,
                row["AAPL.Volume"],
                1,
                1,
                1,
                "unbounded",
                "",
                "",
                high,
                low,
                available,
            ]
        )
    return output.getvalue().encode()


class AppleSample:
    label = f"Plotly AAPL sha256={SHA}; assumed availability close+1h"

    def __init__(self, cache: Path, offline: bool):
        self.cache = cache
        self.offline = offline

    def read(self) -> bytes:
        path = self.cache / (SHA + ".csv")
        if path.is_symlink():
            raise ValueError("invalid source cache")
        if path.exists():
            if not path.is_file() or path.stat().st_size > 100000:
                raise ValueError("invalid source cache")
            raw = path.read_bytes()
        else:
            if self.offline:
                raise ValueError("offline sample cache missing")
            try:
                with urlopen(URL, timeout=15) as response:
                    raw = response.read(100001)
            except HTTPException as exc:
                raise ValueError("sample download failed") from exc
        if digest(raw) != SHA:
            raise ValueError("AAPL source checksum mismatch")
        if not path.exists():
            self.cache.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.cache, delete=False) as temp:
                temp.write(raw)
            staged = Path(temp.name)
            try:
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        return convert(raw)


def fetch_sample(cache: Path, offline: bool) -> Path:
    return import_history(AppleSample(cache, offline), PROFILE, "2015-04-30T21:00:00Z", cache)
