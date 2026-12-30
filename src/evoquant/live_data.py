"""Read-only, timestamp-aware quote ingestion and durable source health.

No exchange account, credentials, orders or strategy execution.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .data import number
from .market import MARKETS
from .report import digest, encoded

SCHEMA = "evoquant.live-quotes/1"
OKX_ENDPOINT = "https://www.okx.com/api/v5/market/ticker"
MIN_INTERVAL_MS = 2_000
REQUEST_LEASE_MS = 15_000
FRESH_MS = 15_000
STALE_MS = 120_000
MAX_SAMPLES = 100_000
MAX_RESPONSE = 128 * 1024
MAX_LOCAL_BATCH = 6500
BATCH_SCHEMA = "evoquant.local-quote-batch/1"
MAX_BATCH_BYTES = 16 << 20


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _key(provider: str, market: str, instrument: str) -> str:
    if not isinstance(provider, str) or not re.fullmatch(r"(okx|local:[A-Za-z0-9._-]{1,60})", provider):
        raise ValueError("provider must be okx or local:<authorized-source>")
    if (
        market not in MARKETS
        or not isinstance(instrument, str)
        or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", instrument)
    ):
        raise ValueError("invalid market or instrument")
    if provider == "okx" and (
        market != "CRYPTO_SPOT" or not re.fullmatch(r"[A-Z0-9]{2,12}-[A-Z0-9]{2,12}", instrument)
    ):
        raise ValueError("OKX adapter accepts public spot pairs only")
    return f"{provider}|{market}|{instrument}"


def _price(value: str) -> str:
    result = number(value, name="quote price")
    if result <= 0:
        raise ValueError("quote prices must be positive")
    return format(result.normalize(), "f")


@dataclass(frozen=True)
class Quote:
    provider: str
    market: str
    instrument: str
    currency: str
    source_time_ms: int
    declared_delay_ms: int
    last: str
    bid: str
    ask: str

    def normalized(self) -> dict:
        _key(self.provider, self.market, self.instrument)
        if not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z][A-Z0-9]{2,9}", self.currency):
            raise ValueError("invalid quote currency")
        if self.provider == "okx" and (self.currency != self.instrument.split("-")[1] or self.declared_delay_ms != 0):
            raise ValueError("invalid OKX spot currency or delay declaration")
        if type(self.source_time_ms) is not int or not 0 < self.source_time_ms < 2**63:
            raise ValueError("invalid provider timestamp")
        if type(self.declared_delay_ms) is not int or not 0 <= self.declared_delay_ms <= 86_400_000:
            raise ValueError("declared delay must be 0..86400000 ms")
        result = asdict(self)
        for field in ("last", "bid", "ask"):
            result[field] = _price(result[field])
        if number(result["bid"], name="bid") > number(result["ask"], name="ask"):
            raise ValueError("crossed or invalid quote spread")
        return result


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate quote JSON key")
        result[key] = value
    return result


def read_local_quote(path: Path) -> Quote:
    """Explicit user-authorized normalized quotation; no remote URL or credentials."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RESPONSE:
        raise ValueError("quote input must be a regular JSON file <=128 KiB")
    obj = json.loads(path.read_bytes(), object_pairs_hook=_unique_pairs)
    if not isinstance(obj, dict) or set(obj) != set(Quote.__dataclass_fields__):
        raise ValueError("quote JSON must contain exactly the normalized contract fields")
    quote = Quote(**obj)
    quote.normalized()
    if not quote.provider.startswith("local:"):
        raise ValueError("file imports must declare local:<authorized-source>, not impersonate a network provider")
    return quote


def _batch_keys(quotes):
    if not isinstance(quotes, (tuple, list)) or not 1 <= len(quotes) <= MAX_LOCAL_BATCH:
        raise ValueError("one bounded batch of 1..6500 quotes is required")
    keys = []
    identity = None
    for quote in quotes:
        if not isinstance(quote, Quote):
            raise TypeError("exact normalized quote object required")
        quote.normalized()
        if not quote.provider.startswith("local:"):
            raise ValueError("batch input must declare an authorized local source")
        pair = (quote.provider, quote.market)
        if identity is None:
            identity = pair
        if pair != identity:
            raise ValueError("one source and market per batch")
        keys.append(_key(quote.provider, quote.market, quote.instrument))
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate stream within batch")
    return keys


def read_local_quote_batch(path: Path) -> tuple[Quote, ...]:
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BATCH_BYTES:
        raise ValueError("quote batch input must be a regular JSON file <=16 MiB")
    with path.open("rb") as file:
        raw = file.read(MAX_BATCH_BYTES + 1)
    if len(raw) > MAX_BATCH_BYTES:
        raise ValueError("quote batch exceeds read bound")
    obj = json.loads(raw, object_pairs_hook=_unique_pairs)
    if (type(obj) is not dict or set(obj) != {"schema", "quotes"} or obj["schema"] != BATCH_SCHEMA
            or type(obj["quotes"]) is not list or not 1 <= len(obj["quotes"]) <= MAX_LOCAL_BATCH):
        raise ValueError("invalid bounded local quote batch")
    if any(type(x) is not dict or set(x) != set(Quote.__dataclass_fields__) for x in obj["quotes"]):
        raise ValueError("exact normalized quote fields required")
    quotes = tuple(Quote(**x) for x in obj["quotes"])
    _batch_keys(quotes)
    return quotes


def parse_okx(raw: bytes, instrument: str) -> Quote:
    _key("okx", "CRYPTO_SPOT", instrument)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("oversized OKX response")
    obj = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(obj, dict) or obj.get("code") != "0":
        raise ValueError("OKX public ticker returned an unsuccessful response")
    rows = obj.get("data")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("expected one OKX ticker")
    row = rows[0]
    if row.get("instType") != "SPOT" or row.get("instId") != instrument:
        raise ValueError("OKX ticker identity mismatch")
    ts = row.get("ts")
    if not isinstance(ts, str) or not re.fullmatch(r"[0-9]{1,19}", ts):
        raise ValueError("OKX timestamp is not an integer millisecond string")
    quote = Quote(
        "okx",
        "CRYPTO_SPOT",
        instrument,
        instrument.split("-")[1],
        int(ts),
        0,
        row.get("last"),
        row.get("bidPx"),
        row.get("askPx"),
    )
    quote.normalized()
    return quote


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "public market endpoint redirect refused", headers, fp)


class QuoteTransportError(ValueError):
    def __init__(self, code: str, retry_ms: int = 0):
        self.code, self.retry_ms = code, retry_ms
        super().__init__(code)


def fetch_okx(instrument: str) -> tuple[Quote, int]:
    """One bounded GET, fixed public endpoint. Return provider time plus measured RTT."""
    _key("okx", "CRYPTO_SPOT", instrument)
    url = OKX_ENDPOINT + "?" + urlencode({"instId": instrument})
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "EvoQuant-Research/0.7.0"})
    start = time.monotonic_ns()
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            if response.status != 200 or urlsplit(response.geturl()).hostname != "www.okx.com":
                raise QuoteTransportError("unexpected_http_response")
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        # Never retry automatically on an access or rate-limit refusal.
        retry = 0
        value = exc.headers.get("Retry-After", "") if exc.headers else ""
        if value.isascii() and value.isdigit() and len(value) <= 6:
            retry = min(int(value) * 1000, 3_600_000)
        if exc.code == 403:
            retry = max(retry, 3_600_000)
        elif exc.code == 429:
            retry = max(retry, 120_000)
        raise QuoteTransportError(f"http_{exc.code}", retry) from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise QuoteTransportError("network_unavailable") from exc
    rtt = (time.monotonic_ns() - start) // 1_000_000
    return parse_okx(raw, instrument), rtt


def freshness(source_time: int, declared_delay: int, current: int) -> str:
    age = current - source_time
    if age < 0:
        return "clock_skew"
    if age > STALE_MS:
        return "stale"
    if declared_delay > 0 or age > FRESH_MS:
        return "delayed"
    return "fresh_snapshot"


class QuoteStore:
    """Dedicated SQLite cache; only local quote history and source health, no account data."""

    def __init__(self, path: Path):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("quote cache must be an existing regular database")

    @classmethod
    def create(cls, path: Path) -> QuoteStore:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(path)) as db:
                db.executescript(
                    "CREATE TABLE metadata (schema TEXT NOT NULL);"
                    "CREATE TABLE streams (key TEXT PRIMARY KEY, attempt TEXT, last_attempt INTEGER,"
                    " last_success INTEGER, result TEXT NOT NULL, failures INTEGER NOT NULL,"
                    " next_allowed INTEGER NOT NULL, rtt INTEGER);"
                    "CREATE TABLE samples (key TEXT NOT NULL, source_time INTEGER NOT NULL, payload TEXT NOT NULL,"
                    " digest TEXT NOT NULL, observed_at INTEGER NOT NULL, rtt INTEGER,"
                    " PRIMARY KEY(key,source_time));"
                    "CREATE TABLE gates (provider TEXT PRIMARY KEY, attempt TEXT, until_ms INTEGER NOT NULL);"
                )
                db.execute("INSERT INTO metadata VALUES (?)", (SCHEMA,))
                db.commit()
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return cls(path)

    @contextmanager
    def _transaction(self, write=False):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("quote cache is missing")
        with closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=15, isolation_level=None)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if [row[0] for row in db.execute("SELECT schema FROM metadata")] != [SCHEMA]:
                    raise ValueError("not an EvoQuant quote cache")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _ensure(db, key):
        db.execute("INSERT OR IGNORE INTO streams VALUES (?,NULL,NULL,NULL,'not_observed',0,0,NULL)", (key,))

    @staticmethod
    def _latest(db, key):
        return db.execute(
            "SELECT source_time,payload,digest,observed_at,rtt FROM samples WHERE key=? ORDER BY source_time DESC LIMIT 1",
            (key,),
        ).fetchone()

    @staticmethod
    def _fail(db, key, current, code, retry_ms=0, rtt=None):
        state = db.execute("SELECT failures FROM streams WHERE key=?", (key,)).fetchone()
        failures = min(state["failures"] + 1, 30)
        delay = max(min(120_000, 2_000 * (2 ** min(failures - 1, 6))), retry_ms)
        db.execute(
            "UPDATE streams SET result=?,failures=?,next_allowed=?,rtt=?,attempt=NULL WHERE key=?",
            (code, failures, current + delay, rtt, key),
        )
        return current + delay

    @classmethod
    def _record(cls, db, key, quote, current, rtt):
        payload = quote.normalized()
        if _key(quote.provider, quote.market, quote.instrument) != key:
            return cls._fail(db, key, current, "identity_mismatch", rtt=rtt)
        if quote.source_time_ms > current:
            return cls._fail(db, key, current, "future_timestamp", rtt=rtt)
        text = encoded(payload).decode("utf-8")
        sha = digest(text.encode("utf-8"))
        latest = cls._latest(db, key)
        if latest and json.loads(latest["payload"])["currency"] != quote.currency:
            return cls._fail(db, key, current, "currency_conflict", rtt=rtt)
        if latest and quote.source_time_ms < latest["source_time"]:
            return cls._fail(db, key, current, "source_regressed", rtt=rtt)
        if latest and quote.source_time_ms == latest["source_time"]:
            if latest["digest"] != sha:
                return cls._fail(db, key, current, "timestamp_conflict", rtt=rtt)
            result = "duplicate"
        else:
            if db.execute("SELECT COUNT(*) FROM samples WHERE key=?", (key,)).fetchone()[0] >= MAX_SAMPLES:
                return cls._fail(db, key, current, "cache_limit", rtt=rtt)
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)", (key, quote.source_time_ms, text, sha, current, rtt))
            result = "accepted"
        db.execute(
            "UPDATE streams SET last_success=?,result=?,failures=0,next_allowed=?,rtt=?,attempt=NULL WHERE key=?",
            (current, result, current + MIN_INTERVAL_MS, rtt, key),
        )
        return current + MIN_INTERVAL_MS

    def _status(self, db, key, current, skip=None):
        row = db.execute("SELECT * FROM streams WHERE key=?", (key,)).fetchone()
        latest = self._latest(db, key)
        payload = None
        quote_state = "not_observed"
        age = None
        if latest:
            if digest(latest["payload"].encode("utf-8")) != latest["digest"]:
                raise ValueError("quote cache digest mismatch")
            payload = json.loads(latest["payload"])
            if Quote(**payload).normalized() != payload or payload["source_time_ms"] != latest["source_time"]:
                raise ValueError("quote cache identity mismatch")
            if _key(payload["provider"], payload["market"], payload["instrument"]) != key:
                raise ValueError("quote cache stream mismatch")
            age = current - payload["source_time_ms"]
            quote_state = freshness(payload["source_time_ms"], payload["declared_delay_ms"], current)
        state = row["result"] if row else "not_observed"
        healthy = state in ("accepted", "duplicate")
        # A failed attempt never turns the previous cached quote into a new success.
        label = quote_state if healthy else ("degraded_cached" if payload else state)
        return {
            "schema": SCHEMA,
            "feed_mode": "public_poll" if key.startswith("okx|") else "user_declared_import",
            "stream": key,
            "status": label,
            "quote_freshness": quote_state,
            "last_result": state,
            "skip_reason": skip,
            "quote": payload,
            "observed_at_ms": latest["observed_at"] if latest else None,
            "quote_age_ms": age,
            "last_attempt_ms": row["last_attempt"] if row else None,
            "last_success_ms": row["last_success"] if row else None,
            "round_trip_ms": row["rtt"] if row else None,
            "consecutive_failures": row["failures"] if row else 0,
            "next_allowed_ms": row["next_allowed"] if row else 0,
            "samples": db.execute("SELECT COUNT(*) FROM samples WHERE key=?", (key,)).fetchone()[0],
            "fresh_for_display": healthy and quote_state == "fresh_snapshot",
            "model_calls": 0,
            "execution_enabled": False,
        }

    def status(self, provider, market, instrument, *, clock=now_ms):
        key = _key(provider, market, instrument)
        with self._transaction() as db:
            return self._status(db, key, clock())

    def ingest_local(self, quote: Quote, *, clock=now_ms):
        quote.normalized()
        if not quote.provider.startswith("local:"):
            raise ValueError("only expressly declared local feeds may be imported")
        key = _key(quote.provider, quote.market, quote.instrument)
        current = clock()
        with self._transaction(write=True) as db:
            self._ensure(db, key)
            db.execute("UPDATE streams SET last_attempt=? WHERE key=?", (current, key))
            self._record(db, key, quote, current, None)
            return self._status(db, key, current)

    def ingest_local_batch(self, quotes, *, clock=now_ms):
        """One transaction, validated up front; same per-stream health/integrity rules."""
        keys = _batch_keys(quotes)
        current = clock()
        if type(current) is not int:
            raise ValueError("integer observation clock required")
        with self._transaction(write=True) as db:
            for quote, key in zip(quotes, keys, strict=True):
                self._ensure(db, key)
                db.execute("UPDATE streams SET last_attempt=? WHERE key=?", (current, key))
                self._record(db, key, quote, current, None)
            return [self._status(db, key, current) for key in keys]

    def status_many(self, provider, market, instruments, *, clock=now_ms):
        """A consistent bounded display snapshot; no network requests."""
        if (not isinstance(instruments, (tuple, list)) or not 1 <= len(instruments) <= MAX_LOCAL_BATCH
                or any(not isinstance(s,str) for s in instruments) or len(set(instruments)) != len(instruments)):
            raise ValueError("1..6500 unique display symbols required")
        keys = [_key(provider, market, s) for s in instruments]
        current = clock()
        if type(current) is not int:
            raise ValueError("integer observation clock required")
        with self._transaction() as db:
            return [self._status(db, key, current) for key in keys]

    def poll_okx(self, instrument: str, *, fetcher=fetch_okx, clock=now_ms):
        key = _key("okx", "CRYPTO_SPOT", instrument)
        start = clock()
        token = uuid4().hex
        with self._transaction(write=True) as db:
            self._ensure(db, key)
            stream = db.execute("SELECT next_allowed FROM streams WHERE key=?", (key,)).fetchone()
            gate = db.execute("SELECT until_ms FROM gates WHERE provider='okx'").fetchone()
            if stream["next_allowed"] > start or (gate and gate["until_ms"] > start):
                return self._status(db, key, start, "rate_limit_or_backoff")
            db.execute(
                "INSERT INTO gates VALUES ('okx',?,?) ON CONFLICT(provider) DO UPDATE SET "
                "attempt=excluded.attempt,until_ms=excluded.until_ms",
                (token, start + REQUEST_LEASE_MS),
            )
            db.execute(
                "UPDATE streams SET attempt=?,last_attempt=?,result='polling',next_allowed=? WHERE key=?",
                (token, start, start + REQUEST_LEASE_MS, key),
            )
        quote, rtt, error, retry = None, None, None, 0
        try:
            quote, rtt = fetcher(instrument)
            quote.normalized()
            if type(rtt) is not int or rtt < 0:
                raise ValueError("invalid RTT")
        except QuoteTransportError as exc:
            error, retry = exc.code, exc.retry_ms
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            error = "invalid_or_unavailable_response"
        finish = clock()
        with self._transaction(write=True) as db:
            claim = db.execute("SELECT attempt FROM streams WHERE key=?", (key,)).fetchone()
            gate = db.execute("SELECT attempt FROM gates WHERE provider='okx'").fetchone()
            if claim["attempt"] != token or not gate or gate["attempt"] != token:
                return self._status(db, key, finish, "expired_request_lease")
            if finish < start:
                error = "local_clock_regressed"
            until = (
                self._fail(db, key, max(finish, start), error, retry, rtt)
                if error
                else self._record(db, key, quote, finish, rtt)
            )
            db.execute("UPDATE gates SET attempt=NULL,until_ms=? WHERE provider='okx'", (until,))
            return self._status(db, key, finish)
