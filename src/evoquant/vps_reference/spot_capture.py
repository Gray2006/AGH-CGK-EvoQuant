"""Verify private OKX historical SPOT captures without requesting any network endpoint."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .research import validate_history
from .window_validation import _utc_ms

SOURCE = "https://www.okx.com/api/v5/market/history-candles"
DAY = 86400000


def verify_capture(directory: Path, plan: dict, retrieval: dict) -> dict:
    """Reconstruct normalized data from exact local raw response hashes.

    Checks shape, pagination, closure, declared instrument mapping and exact
    contiguous interval. Source/time metadata are caller declarations, not a
    cryptographic attestation from the exchange.
    """
    if plan.get("source") != SOURCE or plan.get("instrument_type") != "SPOT" or plan.get("bar") != "1Dutc":
        raise ValueError("expected declared official OKX SPOT daily endpoint")
    start = _utc_ms(plan["start"])
    end = _utc_ms(plan["end"])
    symbols = plan["symbols"]
    if not 2 <= len(symbols) <= 64 or any(
        not s.endswith("USDT") or v != s.removesuffix("USDT") + "-USDT" for s, v in symbols.items()
    ):
        raise ValueError("invalid SPOT mapping")
    if end <= start or end - start > 1000 * DAY or start % DAY or end % DAY:
        raise ValueError("invalid declared UTC capture interval")
    pages = retrieval["pages"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= 2048:
        raise ValueError("invalid capture pages")
    rows = {s: {} for s in symbols}
    cursors = dict.fromkeys(symbols, end)
    filenames = set()
    for page in pages:
        s = page["symbol"]
        if s not in symbols or page["instrument"] != symbols[s] or cursors[s] <= start:
            raise ValueError("unexpected page instrument or pagination past interval")
        uri = urlsplit(page["url"])
        if uri._replace(query="").geturl() != SOURCE:
            raise ValueError("unexpected page origin")
        query = parse_qs(uri.query, strict_parsing=True)
        if query != {"instId": [symbols[s]], "bar": ["1Dutc"], "limit": ["100"], "after": [str(cursors[s])]}:
            raise ValueError("nonmatching page pagination")
        at = datetime.fromisoformat(page["retrieved_at_utc"])
        if at.tzinfo is None or at.utcoffset().total_seconds() != 0 or int(at.timestamp() * 1000) < end:
            raise ValueError("retrieval time must be explicit UTC after interval")
        name = page["filename"]
        if not isinstance(name, str) or Path(name).name != name or name in filenames:
            raise ValueError("unsafe or repeated local capture file")
        filenames.add(name)
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            raise ValueError("capture must be bounded ordinary local file")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != page["raw_sha256"] or len(raw) != page["bytes"]:
            raise ValueError("raw page digest/size mismatch")
        wrapper = json.loads(raw)
        data = wrapper["data"]
        if wrapper["code"] != "0" or not 1 <= len(data) <= 100 or len(data) != page["rows"]:
            raise ValueError("invalid OKX page")
        times = []
        for r in data:
            if len(r) != 9 or r[-1] != "1" or int(r[0]) >= cursors[s]:
                raise ValueError("unclosed, malformed or nonhistorical row")
            t = int(r[0])
            times.append(t)
            if start <= t < end:
                if t in rows[s]:
                    raise ValueError("duplicate capture row")
                rows[s][t] = {"t": t, **dict(zip(("o", "h", "l", "c", "v"), map(float, r[1:6]), strict=True))}
        if times != sorted(set(times), reverse=True):
            raise ValueError("unexpected page ordering")
        cursors[s] = min(times)
    if any(v > start for v in cursors.values()):
        raise ValueError("incomplete pagination")
    if any(sorted(r) != list(range(start, end, DAY)) for r in rows.values()):
        raise ValueError("missing or noncontiguous capture rows")
    hist = validate_history({s: [r[t] for t in sorted(r)] for s, r in rows.items()}, "1d", end)
    normalized = json.dumps(hist, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if hashlib.sha256(normalized).hexdigest() != retrieval["history_file_sha256"]:
        raise ValueError("normalized snapshot digest mismatch")
    return hist
