"""Bounded public A-share minute observations. Not ticks, orders, or a full market feed."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from .live_data import QuoteTransportError, _NoRedirect

BASE_URL = "https://quotes.sina.cn/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData"
MAX_BYTES = 64 * 1024
CHINA = timezone(timedelta(hours=8))
PROVIDER = "sina_public_minute"


def ticker(symbol: str) -> str:
    if type(symbol) is not str or not re.fullmatch(r"(?:00\d{4}|30[01]\d{3}|60\d{4}|68[89]\d{3})", symbol):
        raise ValueError("supported Shanghai/Shenzhen A-share security code required")
    return ("sh" if symbol.startswith(("60", "68")) else "sz") + symbol


def _decimal(value, *, positive=False):
    if type(value) is not str or not re.fullmatch(r"\d{1,15}(?:\.\d{1,8})?", value):
        raise ValueError("invalid provider decimal")
    n = Decimal(value)
    if n > Decimal("1e15") or (positive and n <= 0):
        raise ValueError("invalid provider value")
    return n


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate observation JSON key")
        out[key] = value
    return out


def parse_minute(raw: bytes, symbol: str, captured_ms: int):
    ticker(symbol)
    if len(raw) > MAX_BYTES or type(captured_ms) is not int:
        raise ValueError("invalid observation response")
    # JSONP is never evaluated. Only the exact data payload is decoded.
    text = raw.decode("utf-8").strip()
    match = re.fullmatch(r"(?:/\*[^*]*\*/\s*)?=\((\[.*\])\);", text, flags=re.DOTALL)
    if not match:
        raise ValueError("unsupported provider response")
    rows = json.loads(match.group(1), object_pairs_hook=_unique)
    if type(rows) is not list or not 1 <= len(rows) <= 3:
        raise ValueError("expected one to three minute observations")
    observations = {}
    for row in rows:
        if type(row) is not dict or set(row) != {"day", "open", "high", "low", "close", "volume", "amount"}:
            raise ValueError("unexpected provider fields")
        ts = datetime.strptime(row["day"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CHINA)
        if ts.strftime("%Y-%m-%d %H:%M:%S") != row["day"]:
            raise ValueError("noncanonical timestamp")
        stamp = int(ts.timestamp() * 1000)
        prices = {k: _decimal(row[k], positive=True) for k in ("open", "high", "low", "close")}
        volume, amount = (_decimal(row[k]) for k in ("volume", "amount"))
        if (
            volume != volume.to_integral_value()
            or not prices["low"]
            <= min(prices["open"], prices["close"])
            <= max(prices["open"], prices["close"])
            <= prices["high"]
        ):
            raise ValueError("invalid provider OHLCV")
        if stamp in observations:
            raise ValueError("duplicate minute timestamp")
        observations[stamp] = {
            "provider": PROVIDER,
            "market": "CN_A",
            "instrument": symbol,
            "currency": "CNY",
            "source_time_ms": stamp,
            "source_time": ts.isoformat(),
            "captured_ms": captured_ms,
            "kind": "minute_snapshot",
            "prices": {k: str(v) for k, v in prices.items()},
            "volume": str(volume),
            "amount": str(amount),
            "last": str(prices["close"]),
            "notice": "Public one-minute observation; not an exchange-certified tick or executable price.",
        }
    completed = [stamp for stamp in observations if stamp <= captured_ms]
    if not completed:
        raise ValueError("no observation at or before capture time")
    return observations[max(completed)]


def fetch_minute(symbol):
    code = ticker(symbol)
    url = BASE_URL + "?" + urlencode({"symbol": code, "scale": "1", "ma": "no", "datalen": "3"})
    req = Request(url, headers={"Accept": "application/javascript", "User-Agent": "EvoQuant-Public-Research/0.9"})
    try:
        with build_opener(_NoRedirect()).open(req, timeout=8) as response:
            if response.status != 200 or urlsplit(response.geturl()).hostname != "quotes.sina.cn":
                raise QuoteTransportError("unexpected_response", 60_000)
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        # Refusal/backoff is honored; no alternate endpoints or credentials.
        wait = 3_600_000 if exc.code == 403 else 120_000 if exc.code == 429 else 60_000
        retry = exc.headers.get("Retry-After", "") if exc.headers else ""
        if retry.isascii() and retry.isdigit() and len(retry) <= 6:
            wait = max(wait, min(int(retry) * 1000, 3_600_000))
        raise QuoteTransportError(f"http_{exc.code}", wait) from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise QuoteTransportError("unavailable", 60_000) from exc
    return parse_minute(raw, symbol, time.time_ns() // 1_000_000)


def classify(observation, now_ms):
    if observation is None:
        return "unavailable"
    age = now_ms - observation["source_time_ms"]
    if age < 0:
        return "clock_skew"
    if age <= 90_000:
        return "recent_minute"
    if age <= 180_000:
        return "delayed_minute"
    return "stale"
