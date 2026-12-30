"""One-session-at-a-time simulated policy/ledger restart acceptance harness.

A bounded reference adapter, not the production scheduler or a broker.
Reconstruct decisions from previously committed observations, never a future
event plan. Store observations, policy receipts and ledger events atomically.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from . import managed_exit_audit as exits
from . import managed_risk_audit as risk
from .paper import JournalIntegrityError, PaperJournal, _decode, _event, _json, _state
from .report import digest, encoded

SCHEMA = "evoquant.managed-session-audit/1"
MAX_SESSIONS = 128
MAX_INPUT = 32768


def _hash(value):
    return digest(encoded(value))


def _bounded(value):
    if len(encoded(value)) > MAX_INPUT:
        raise ValueError("session audit input exceeds bound")


def _policies(config):
    risk._fields(config, {"schema", "exit_policy", "risk_policy"})
    if config["schema"] != SCHEMA:
        raise ValueError("unsupported managed session schema")
    e, r = config["exit_policy"], config["risk_policy"]
    risk._fields(e, {"schema", "currency", "cash", "positions"})
    risk._fields(r, {"schema", "mode", "account_limits", "overrides", "lookback", "confirmations", "symbols"})
    _bounded(config)
    return e, r


def _reports(config, observations):
    e, r = _policies(config)
    if not 1 <= len(observations) <= MAX_SESSIONS:
        raise ValueError("session audit history outside bound")
    for observed in observations:
        risk._fields(observed, {"exit", "risk"})
        _bounded(observed)
        for key in ("session", "open_at", "close_at"):
            if observed["exit"].get(key) != observed["risk"].get(key):
                raise ValueError("risk and exit session boundaries differ")
    er = exits.build({**e, "rows": [x["exit"] for x in observations]})
    rr = risk.plan({**r, "rows": [x["risk"] for x in observations]})
    if not {p["symbol"] for p in e["positions"]} <= set(r["symbols"]):
        raise ValueError("position missing from declared risk universe")
    return er, rr


def _receipts(config, observations):
    er, rr = _reports(config, observations)
    seed = er["seed_events"]
    events = list(seed)
    receipts = []
    previous = _hash(config)
    floors = {}
    for observed, erow, rrow in zip(observations, er["sessions"], rr["recommendations"], strict=True):
        decisions = []
        for decision in erow["decisions"]:
            symbol = decision["symbol"]
            if decision["signal"] is not None:
                floors[symbol] = decision["signal"]["thresholds"]["trailing_stop"]
            intent = decision["exit_intent"]
            decisions.append({
                **decision,
                "intent_id": _hash({"symbol": symbol, "intent": intent}) if intent is not None else None,
                "trailing_floor": floors.get(symbol, "0"),
            })
        receipt = {
            "session": erow["session"],
            "observation_sha256": _hash(observed),
            "previous_sha256": previous,
            "decisions": decisions,
            "risk": rrow,
            "state_after": erow["state_after"],
            "ledger_state_sha256": erow["state_sha256"],
            "event_group_sha256": _hash(erow["events"]),
            "cumulative_fees": sum(d["fee"] for d in decisions) + (
                receipts[-1]["cumulative_fees"] if receipts else sum(p["entry_fee"] for p in config["exit_policy"]["positions"])
            ),
        }
        receipt["receipt_sha256"] = _hash(receipt)
        previous = receipt["receipt_sha256"]
        receipts.append(receipt)
        events.extend(erow["events"])
    return receipts, events, er["final_state"]


class ManagedSessionAudit:
    """Atomic restartable reference; accepts exactly one realized session at a time."""

    def __init__(self, path):
        self.journal = PaperJournal(Path(path))

    @classmethod
    def create(cls, path, config, first):
        # Validate before exclusive file creation. First session is already observed,
        # not a placeholder or another session from the future.
        receipts, events, state = _receipts(config, [first])
        policy = config["exit_policy"]
        j = PaperJournal.create(Path(path), currency=policy["currency"], cash=policy["cash"],
                                kind="history", binding=_hash(config))
        result = cls(path)
        # An interrupted initialization leaves no usable policy table; it cannot
        # silently reopen/seed the same account again.
        with j._transaction(write=True) as conn:
            _, book, head, known = j._load(conn)
            conn.execute("CREATE TABLE managed_config (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
            conn.execute("CREATE TABLE managed_sessions (seq INTEGER PRIMARY KEY, session TEXT UNIQUE NOT NULL, "
                         "observation TEXT NOT NULL, receipt TEXT NOT NULL)")
            conn.execute("INSERT INTO managed_config VALUES (1, ?)", (_json(config),))
            result._append(conn, book, head, known, events, first, receipts[0], state, 1)
        return result

    @staticmethod
    def _append(conn, book, head, known, events, observed, receipt, state, sequence):
        prepared = [_event(event) for event in events]
        result, _ = PaperJournal._append(conn, book, head, known, prepared)
        if any(r["replayed"] for r in result) or _state(book) != state:
            raise JournalIntegrityError("managed session ledger state differs")
        conn.execute("INSERT INTO managed_sessions VALUES (?, ?, ?, ?)",
                     (sequence, receipt["session"], _json(observed), _json(receipt)))

    def _load(self, conn):
        try:
            account, book, head, known = self.journal._load(conn)
            header = conn.execute("SELECT id, payload FROM managed_config").fetchall()
            if len(header) != 1 or header[0][0] != 1:
                raise ValueError("missing managed policy")
            config = _decode(header[0][1])
            e, _ = _policies(config)
            if (account.get("kind"), account.get("binding"), account["currency"], account["cash"]) != (
                    "history", _hash(config), e["currency"], e["cash"]):
                raise ValueError("frozen policy/account binding differs")
            rows = conn.execute("SELECT seq, session, observation, receipt FROM managed_sessions ORDER BY seq LIMIT ?",
                                (MAX_SESSIONS + 1,)).fetchall()
            observations = []
            stored = []
            for sequence, session, raw, receipt in rows:
                if sequence != len(observations) + 1 or len(observations) >= MAX_SESSIONS:
                    raise ValueError("managed history sequence or limit mismatch")
                observation = _decode(raw)
                record = _decode(receipt)
                if session != observation["exit"]["session"] or session != record["session"]:
                    raise ValueError("managed history session mismatch")
                observations.append(observation)
                stored.append(record)
            receipts, events, state = _receipts(config, observations)
            if encoded(stored) != encoded(receipts):
                raise ValueError("policy receipt replay mismatch")
            if [(k, v[0]) for k, v in known.items()] != [_event(e) for e in events] or _state(book) != state:
                raise ValueError("journal is not the verified managed history prefix")
            return config, book, head, known, observations, receipts, events
        except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
            raise JournalIntegrityError(f"managed session integrity check failed: {exc}") from exc

    def status(self):
        with self.journal._transaction(write=False) as conn:
            config, book, head, known, _, receipts, _ = self._load(conn)
            return self._status(config, book, head, known, receipts)

    @staticmethod
    def _status(config, book, head, known, receipts):
        return {"schema": SCHEMA, "policy_sha256": _hash(config), "sessions": len(receipts),
                "last": receipts[-1], "ledger": {"head_sha256": head, "event_count": len(known), "state": _state(book)}}

    def advance(self, observed):
        _bounded(observed)
        risk._fields(observed, {"exit", "risk"})
        with self.journal._transaction(write=True) as conn:
            config, book, head, known, observations, receipts, events = self._load(conn)
            # Retrying the identical last or earlier session is safe. A conflicting
            # revision is rejected, not substituted into the already traded history.
            for old, receipt in zip(observations, receipts, strict=True):
                if old["exit"]["session"] == observed["exit"].get("session"):
                    if encoded(old) != encoded(observed):
                        raise ValueError("observation conflicts with a committed session")
                    return {"replayed": True, "receipt": receipt}
            new_receipts, new_events, state = _receipts(config, [*observations, observed])
            if new_receipts[:-1] != receipts or new_events[:len(events)] != events:
                raise JournalIntegrityError("new observation changes an earlier commitment")
            receipt = new_receipts[-1]
            self._append(conn, book, head, known, new_events[len(events):], observed,
                         receipt, state, len(new_receipts))
            return {"replayed": False, "receipt": receipt}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "advance", "status"):
        cmd = cmds.add_parser(action)
        cmd.add_argument("--db", type=Path, required=True)
        if action == "create":
            cmd.add_argument("--policy", type=Path, required=True)
        if action != "status":
            cmd.add_argument("--observation", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "create":
        result = ManagedSessionAudit.create(args.db, risk._read(args.policy, max_bytes=MAX_INPUT),
                                            risk._read(args.observation, max_bytes=MAX_INPUT)).status()
    elif args.action == "advance":
        result = ManagedSessionAudit(args.db).advance(risk._read(args.observation, max_bytes=MAX_INPUT))
    else:
        result = ManagedSessionAudit(args.db).status()
    print(encoded(result).decode(), end="")


if __name__ == "__main__":
    main()
