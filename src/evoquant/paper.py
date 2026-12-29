"""Transactional, replayable paper-account journal; no market or brokerage access."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from .ledger import AShareLedger, Order, PaperLedger, ShareSession

SCHEMA = "evoquant.paper-journal/1"
MAX_EVENTS = 20_000
MAX_BATCH = 1_024
MAX_EVENT_BYTES = 32_768
MAX_BATCH_BYTES = 4 * 1024 * 1024


class JournalIntegrityError(ValueError):
    """Stored history is inconsistent; do not modify this account."""


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _fields(value, expected: set[str]):
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"expected exactly these fields: {', '.join(sorted(expected))}")


def _name(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("invalid or oversized identifier")
    return value


def _book(config: dict) -> PaperLedger:
    fields = {"schema", "kind", "currency", "cash"}
    if isinstance(config, dict) and config.get("kind") in ("history", "continuous"):
        fields.add("binding")
    _fields(config, fields)
    if config["schema"] != SCHEMA:
        raise ValueError("unsupported paper journal schema")
    currency = _name(config["currency"])
    if config["kind"] in ("history", "continuous"):
        binding = config["binding"]
        if not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{64}", binding):
            raise ValueError("history account requires a frozen plan digest")
        return PaperLedger(currency, config["cash"])
    if config["kind"] == "paper":
        return PaperLedger(currency, config["cash"])
    if config["kind"] == "a_share" and currency == "CNY":
        return AShareLedger(config["cash"])
    raise ValueError("invalid account kind or currency")


def _event(value: dict) -> tuple[str, str]:
    if not isinstance(value, dict):
        raise TypeError("event must be a JSON object")
    event_id = _name(value.get("id"))
    raw = _json(value)
    if len(raw.encode("utf-8")) > MAX_EVENT_BYTES:
        raise ValueError("event exceeds the size limit")
    return event_id, raw


def _apply(book: PaperLedger, event: dict) -> None:
    action = event.get("action")
    common = {"id", "action"}
    _name(event.get("id"))
    if action == "submit":
        _fields(event, common | {"order_id", "order"})
        _fields(event["order"], {"symbol", "side", "lots", "limit", "fee"})
        _name(event["order"]["symbol"])
        book.submit(_name(event["order_id"]), Order(**event["order"]))
    elif action == "cancel":
        _fields(event, common | {"order_id"})
        book.cancel(_name(event["order_id"]))
    elif action == "fill":
        _fields(event, common | {"order_id", "price", "cash_delay"})
        book.fill(_name(event["order_id"]), event["price"], cash_delay=event["cash_delay"])
    elif action == "advance":
        _fields(event, common)
        book.advance()
    elif action == "set_session":
        _fields(event, common | {"rules"})
        if not isinstance(book, AShareLedger) or not isinstance(event["rules"], dict):
            raise ValueError("session rules are only supported for the declared A-share model")
        rules = {}
        for key, rule in event["rules"].items():
            _fields(rule, {"lower", "upper", "buy", "sell"})
            rules[_name(key)] = ShareSession(**rule)
        book.set_session(rules)
    else:
        raise ValueError("unsupported journal action")


def _state(book: PaperLedger) -> dict:
    """All state needed for exact replay, including order IDs and obligations."""
    result = {
        "currency": book.currency,
        "session": book._session,
        "settled_cash": book._cash,
        "available_cash": book.available,
        "frozen_cash": book.frozen,
        "unsettled_cash": book.unsettled,
        "pending": {str(k): v for k, v in sorted(book._pending.items())},
        "positions": dict(sorted(book._positions.items())),
        "open_orders": {k: asdict(o) for k, o in sorted(book._orders.items())},
        "seen_order_ids": sorted(book._seen),
    }
    if isinstance(book, AShareLedger):
        result["session_rules"] = {k: asdict(v) for k, v in sorted(book._rules.items())}
        result["bought_today"] = dict(sorted(book._today.items()))
    return result


def _receipt(seq: int, previous: str, event_id: str, raw: str, state: dict) -> dict:
    state_hash = _digest(state)
    head = _digest([SCHEMA, seq, previous, event_id, raw, state_hash])
    return {"seq": seq, "event_id": event_id, "head_sha256": head, "state_sha256": state_hash}


def _decode(raw: str):
    value = json.loads(raw)
    if _json(value) != raw:
        raise ValueError("noncanonical stored JSON")
    return value


class PaperJournal:
    """One local SQLite account, no network. Replays before any read or mutation."""

    def __init__(self, path: Path):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("paper journal must be an existing regular database")

    @classmethod
    def create(
        cls, path: Path, *, currency: str, cash: int, kind: str = "paper", binding: str | None = None
    ) -> PaperJournal:
        path = Path(path)
        config = {"schema": SCHEMA, "kind": kind, "currency": currency, "cash": cash}
        if kind in ("history", "continuous") or binding is not None:
            config["binding"] = binding
        _book(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation: never initialize or overwrite an existing account or CSV.
        path.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "CREATE TABLE account (id INTEGER PRIMARY KEY CHECK(id=1), "
                    "config TEXT NOT NULL, count INTEGER NOT NULL, head TEXT NOT NULL)"
                )
                conn.execute(
                    "CREATE TABLE events (seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, "
                    "payload TEXT NOT NULL, previous TEXT NOT NULL, head TEXT NOT NULL, state_hash TEXT NOT NULL)"
                )
                conn.execute("INSERT INTO account VALUES (1, ?, 0, ?)", (_json(config), _digest(config)))
                conn.commit()
        except BaseException:
            # This path was created exclusively by this call, never a pre-existing account.
            path.unlink(missing_ok=True)
            raise
        return cls(path)

    @contextmanager
    def _transaction(self, *, write: bool):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("paper journal no longer exists as a regular file")
        # Even a verification read may need SQLite's automatic hot-journal crash recovery;
        # use existing-file mode, never implicitly create a database.
        uri = self.path.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=15, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @staticmethod
    def _load(conn):
        try:
            header = conn.execute("SELECT id, config, count, head FROM account").fetchall()
            if len(header) != 1 or header[0][0] != 1:
                raise ValueError("missing or duplicate account header")
            _, config_raw, expected_count, expected_head = header[0]
            if type(expected_count) is not int or not 0 <= expected_count <= MAX_EVENTS:
                raise ValueError("invalid journal event count")
            config = _decode(config_raw)
            book = _book(config)
            head = _digest(config)
            known = {}
            rows = conn.execute("SELECT seq, event_id, payload, previous, head, state_hash FROM events ORDER BY seq")
            for seq, event_id, raw, previous, recorded_head, state_hash in rows:
                if seq != len(known) + 1 or seq > expected_count or previous != head or event_id in known:
                    raise ValueError("journal sequence or predecessor mismatch")
                event = _decode(raw)
                if _event(event) != (event_id, raw):
                    raise ValueError("journal event identity mismatch")
                _apply(book, event)
                receipt = _receipt(seq, previous, event_id, raw, _state(book))
                if (recorded_head, state_hash) != (receipt["head_sha256"], receipt["state_sha256"]):
                    raise ValueError("journal event or state digest mismatch")
                head = recorded_head
                known[event_id] = (raw, receipt)
            if len(known) != expected_count or head != expected_head:
                raise ValueError("journal head or event count mismatch")
            return config, book, head, known
        except (ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            raise JournalIntegrityError(f"paper journal integrity check failed: {exc}") from exc

    @staticmethod
    def _status(config, book, head, known) -> dict:
        state = _state(book)
        result = {
            "status": "VERIFIED_SIMULATION",
            "schema": SCHEMA,
            "kind": config["kind"],
            "event_count": len(known),
            "head_sha256": head,
            "state_sha256": _digest(state),
            "state": state,
        }
        if config["kind"] in ("history", "continuous"):
            result["binding"] = config["binding"]
        return result

    def status(self) -> dict:
        with self._transaction(write=False) as conn:
            return self._status(*self._load(conn))

    @staticmethod
    def _append(conn, book, head, known, prepared):
        receipts = []
        for event_id, raw in prepared:
            prior = known.get(event_id)
            if prior is not None:
                if prior[0] != raw:
                    raise ValueError("event ID reused with different content")
                receipts.append({**prior[1], "replayed": True})
                continue
            seq = len(known) + 1
            if seq > MAX_EVENTS:
                raise ValueError("journal event limit reached")
            try:
                _apply(book, _decode(raw))
            except KeyError as exc:
                raise ValueError(f"unknown or inactive order: {exc}") from exc
            receipt = _receipt(seq, head, event_id, raw, _state(book))
            conn.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                (seq, event_id, raw, head, receipt["head_sha256"], receipt["state_sha256"]),
            )
            head = receipt["head_sha256"]
            known[event_id] = (raw, receipt)
            receipts.append({**receipt, "replayed": False})
        conn.execute("UPDATE account SET count=?, head=? WHERE id=1", (len(known), head))
        return receipts, head

    def apply_many(self, events: list[dict]) -> list[dict]:
        """Apply a bounded unit atomically; identical IDs replay, conflicting IDs reject."""
        if not isinstance(events, list) or not 1 <= len(events) <= MAX_BATCH:
            raise ValueError(f"provide 1..{MAX_BATCH} events in a batch")
        prepared = [_event(event) for event in events]
        if sum(len(raw.encode("utf-8")) for _, raw in prepared) > MAX_BATCH_BYTES:
            raise ValueError("journal batch exceeds the byte limit")
        with self._transaction(write=True) as conn:
            config, book, head, known = self._load(conn)
            if config["kind"] in ("history", "continuous"):
                raise ValueError("bound history account only accepts its frozen session plan")
            receipts, _ = self._append(conn, book, head, known, prepared)
        return receipts

    def advance_history(
        self, identity: dict, groups: list[list[dict]], expected: list[str], max_sessions: int, *, series=None
    ) -> dict:
        """Verify the exact frozen plan and advance whole groups in one locked transaction."""
        if (
            not isinstance(identity, dict)
            or identity.get("schema") != "evoquant.history-paper/1"
            or identity.get("plan_sha256") != _digest(groups)
            or identity.get("state_hashes_sha256") != _digest(expected)
        ):
            raise ValueError("history plan digest mismatch")
        binding = _digest(identity) if series is None else series[0]
        if type(max_sessions) is not int or not 0 <= max_sessions <= 256:
            raise ValueError("history batch must have 0..256 sessions")
        if not groups or len(expected) != len(groups):
            raise ValueError("invalid history session plan")
        prepared, ends = [], [0]
        for group in groups:
            if not isinstance(group, list) or not 1 <= len(group) <= 3:
                raise ValueError("invalid history session event group")
            prepared.extend(_event(event) for event in group)
            ends.append(len(prepared))
        if len(prepared) > MAX_EVENTS or len({k for k, _ in prepared}) != len(prepared):
            raise ValueError("oversized or duplicate history plan")
        with self._transaction(write=max_sessions > 0) as conn:
            config, book, head, known = self._load(conn)
            if config["kind"] != ("history" if series is None else "continuous") or config["binding"] != binding:
                raise ValueError("history snapshot, strategy or account binding differs")
            if series is not None:
                _, rows, as_of = series
                if len(rows) != len(groups) or not max_sessions:
                    raise ValueError("invalid append-only history")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS series(id INTEGER PRIMARY KEY CHECK(id=1), "
                    "size INTEGER, checksum TEXT, cutoff TEXT)"
                )
                old = conn.execute("SELECT size,checksum,cutoff FROM series WHERE id=1").fetchone()
                if old:
                    n, checksum, cutoff = old
                    if n > len(rows) or as_of < cutoff or _digest(rows[:n]) != checksum:
                        raise JournalIntegrityError("连续模拟拒绝历史修订、缩短或截止时间倒退")
                elif known:
                    raise JournalIntegrityError("连续模拟缺少历史检查点")
                conn.execute("INSERT OR REPLACE INTO series VALUES(1,?,?,?)", (len(rows), _digest(rows), as_of))
            prefix = len(known)
            if prefix not in ends or [(k, v[0]) for k, v in known.items()] != prepared[:prefix]:
                raise JournalIntegrityError("stored events are not the exact complete-session plan prefix")
            prior = ends.index(prefix)
            previous_receipts = [value[1] for value in known.values()]
            for index in range(prior):
                if previous_receipts[ends[index + 1] - 1]["state_sha256"] != expected[index]:
                    raise JournalIntegrityError("stored history state does not match reconciled prefix")
            target = min(len(groups), prior + max_sessions)
            if target > prior:
                tail = prepared[prefix : ends[target]]
                if len(tail) > MAX_BATCH or sum(len(raw.encode("utf-8")) for _, raw in tail) > MAX_BATCH_BYTES:
                    raise ValueError("history transaction exceeds batch limits")
                receipts, head = self._append(conn, book, head, known, tail)
                for index in range(prior, target):
                    if receipts[ends[index + 1] - prefix - 1]["state_sha256"] != expected[index]:
                        raise JournalIntegrityError("new history journal state differs from reconciled plan")
            return {
                "completed_sessions": target,
                "new_sessions": target - prior,
                "total_sessions": len(groups),
                "ledger": self._status(config, book, head, known),
            }

    def apply(self, event: dict) -> dict:
        return self.apply_many([event])[0]


def read_events(path: Path) -> list[dict]:
    """Strict, bounded UTF-8 JSONL input; rejects duplicate object keys."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BATCH_BYTES:
        raise ValueError("event input must be a regular JSONL file of at most 4 MiB")

    def unique_pairs(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise ValueError("duplicate event JSON key")
            result[key] = val
        return result

    events = []
    with path.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            if len(events) >= MAX_BATCH or len(line.encode("utf-8")) > MAX_EVENT_BYTES:
                raise ValueError("too many or oversized event records")
            events.append(json.loads(line, object_pairs_hook=unique_pairs))
    return events
