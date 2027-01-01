"""Opt-in local exact economic-path reuse audit for frozen shadow experiments.

Identity is a veto, not a proof of independent sources, actual returns or
external preregistration. Fingerprints cover exact whole/training/holdout
return sequences, not approximate or unequal-length partial paths. No fitting
or deployment here. Sidecar and legacy arena event commit together.
"""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from itertools import pairwise

from .financial_cognition import _decimal, _sha
from .report import digest, encoded

SCHEMA = "evoquant.shadow-evidence-audit/1"
TABLE = "arena_evidence_v1"
MAX_EVENTS = 10000
MAX_WITNESSES = 8
MAX_PRICE_DIGITS = 48
MAX_PRICE_EXPONENT = 48
MATCH_RULES = (
    ("full", "full", "economic_path_reused"),
    ("holdout", "holdout", "economic_holdout_reused"),
    ("training", "holdout", "economic_prior_holdout_in_training"),
    ("training", "full", "economic_prior_holdout_in_training"),
    ("holdout", "training", "economic_prior_training_in_holdout"),
    ("holdout", "full", "economic_prior_training_in_holdout"),
    ("full", "holdout", "economic_prior_holdout_reused_as_series"),
)
ECONOMIC_FLAGS = frozenset(rule[2] for rule in MATCH_RULES)
LEGACY_FLAG = "legacy_economic_history_unverified"


def _price_fraction(raw):
    # Exact declared decimal representation, not binary float or rounded ratios.
    if type(raw) is str and len(raw) > 256:
        raise ValueError("strict economic path price representation too long")
    v = _decimal(raw, "0.00000001", 10**12)
    parts = v.as_tuple()
    digits = list(parts.digits)
    exponent = parts.exponent
    # Strip only literal trailing decimal zeroes; Decimal.normalize can round.
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exponent += 1
    if len(digits) > MAX_PRICE_DIGITS or abs(exponent) > MAX_PRICE_EXPONENT:
        raise ValueError("strict economic path decimal precision exceeds bound")
    numerator = int("".join(map(str, digits)))
    return Fraction(numerator * 10**exponent, 1) if exponent >= 0 else Fraction(numerator, 10 ** (-exponent))


def _path_identity(ratios):
    h = hashlib.sha256(b"evoquant.shadow-exact-return-ratio/1\0")
    h.update(len(ratios).to_bytes(4, "big"))
    for ratio in ratios:
        for part in (ratio.numerator, ratio.denominator):
            value = str(part).encode("ascii")
            h.update(len(value).to_bytes(2, "big"))
            h.update(value)
    return {"sha256": h.hexdigest(), "count": len(ratios)}


def economic_identity(data):
    """Call only after normal shadow chronology/price/fee validation."""
    bars, split = data["bars"], data["train_size"]
    if type(bars) is not list or not 10 <= split <= len(bars) - 8 or len(bars) > 10000:
        raise ValueError("strict economic path outside shadow bounds")
    prices = [_price_fraction(row["close"]) for row in bars]
    ratios = [b / a for a, b in pairwise(prices)]
    # The first holdout return is split-1 -> split, exactly as the old arena.
    return {
        "full": _path_identity(ratios),
        "training": _path_identity(ratios[: split - 1]),
        "holdout": _path_identity(ratios[split - 1 :]),
    }


def _matches(current, old):
    # Reusing only the same training history may be legitimate; the independent
    # holdout or a complete relabeled series is the veto.
    return sorted({reason for new, previous, reason in MATCH_RULES if current[new] == old[previous]})


def _identity_key(role, identity):
    row = identity[role]
    return role, row["sha256"], row["count"]


def _indexed_duplicates(identity, index, prior_by_seq):
    """Recompute all exact recorded duplicate identities, not only witnesses.

    Bounded bitsets permit validation even if every prior experiment shares
    a path. Each role/key mask has at most MAX_EVENTS bits; witnesses are
    capped independently. This is local consistency, not source authenticity.
    """
    reason_masks = {}
    all_matches = 0
    for new, previous, reason in MATCH_RULES:
        row = identity[new]
        mask = index.get((previous, row["sha256"], row["count"]), 0)
        if mask:
            reason_masks[reason] = reason_masks.get(reason, 0) | mask
            all_matches |= mask
    count = all_matches.bit_count()
    witnesses = []
    remaining = all_matches
    while remaining and len(witnesses) < MAX_WITNESSES:
        bit = remaining & -remaining
        seq = bit.bit_length()
        prior = prior_by_seq[seq]
        witnesses.append(
            {
                "strict_seq": seq,
                "arena_receipt": prior["arena_receipt"],
                "reasons": sorted(reason for reason, mask in reason_masks.items() if mask & bit),
            }
        )
        remaining ^= bit
    return count, set(reason_masks), witnesses


def _index_identity(index, identity, seq):
    bit = 1 << (seq - 1)
    for role in ("full", "training", "holdout"):
        key = _identity_key(role, identity)
        index[key] = index.get(key, 0) | bit


def _table_exists(db, name=TABLE):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def preflight_bound(db):
    if _table_exists(db, "arena_events") and db.execute("SELECT COUNT(*) FROM arena_events").fetchone()[0] > MAX_EVENTS:
        raise ValueError("strict evidence registry exceeds bound; use separately scoped archive")


def _check_identity(value):
    if type(value) is not dict or set(value) != {"full", "training", "holdout"}:
        raise ValueError("invalid strict identity schema")
    for x in value.values():
        if type(x) is not dict or set(x) != {"sha256", "count"}:
            raise ValueError("invalid strict identity record")
        _sha(x["sha256"])
        if type(x["count"]) is not int or not 1 <= x["count"] <= 9999:
            raise ValueError("invalid strict identity count")
    if (
        value["full"]["count"] != value["training"]["count"] + value["holdout"]["count"]
        or value["training"]["count"] < 9
        or value["holdout"]["count"] < 8
    ):
        raise ValueError("invalid strict identity split counts")


def _linked_arena(payload, checksum, scope, arena_seq):
    if type(payload) is not str or type(checksum) is not str or digest(payload.encode()) != checksum:
        raise ValueError("strict linked arena checksum mismatch")
    old = json.loads(payload)
    if (
        type(old) is not dict
        or not {"scope", "seq", "receipt", "freeze_id"} <= set(old)
        or old["scope"] != scope
        or old["seq"] != arena_seq
    ):
        raise ValueError("strict linked arena identity mismatch")
    _sha(old["receipt"])
    _sha(old["freeze_id"])
    return old


def _entries(db):
    """Validate sidecar chain plus exact linked arena payload checksums."""
    if not _table_exists(db):
        return {}
    count = db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
    if count > MAX_EVENTS:
        raise ValueError("strict evidence registry exceeds bound")
    query = f"""SELECT e.seq,e.scope,e.arena_seq,e.payload,e.checksum,a.payload,a.checksum
                FROM {TABLE} e LEFT JOIN arena_events a ON a.scope=e.scope AND a.seq=e.arena_seq
                ORDER BY e.seq"""
    out = {}
    prior_by_seq = {}
    identity_index = {}
    parent = None
    for index, (seq, scope, arena_seq, payload, checksum, ap, ac) in enumerate(db.execute(query), 1):
        if type(payload) is not str or type(checksum) is not str or digest(payload.encode()) != checksum:
            raise ValueError("strict evidence checksum mismatch")
        event = json.loads(payload)
        fields = {
            "schema",
            "seq",
            "parent",
            "scope",
            "arena_seq",
            "arena_receipt",
            "freeze_id",
            "arena_checksum",
            "identity",
            "legacy_unverified_count",
            "duplicate_count",
            "witnesses",
            "flags",
            "registry_order_only",
            "external_independence_verified",
            "training_allowed",
            "automatic_deployment",
        }
        if type(event) is not dict or set(event) != fields:
            raise ValueError("invalid strict evidence schema")
        if (
            event["schema"] != SCHEMA
            or seq != index
            or event["seq"] != seq
            or event["scope"] != scope
            or event["arena_seq"] != arena_seq
            or event["parent"] != parent
            or event["arena_checksum"] != ac
        ):
            raise ValueError("broken strict evidence chain")
        linked = _linked_arena(ap, ac, scope, arena_seq)
        if linked["receipt"] != event["arena_receipt"] or linked["freeze_id"] != event["freeze_id"]:
            raise ValueError("strict linked arena receipt mismatch")
        if (
            event["registry_order_only"] is not True
            or event["external_independence_verified"] is not False
            or event["training_allowed"] is not False
            or event["automatic_deployment"] is not False
        ):
            raise ValueError("invalid strict evidence safety declarations")
        _check_identity(event["identity"])
        flags = event["flags"]
        if (
            type(flags) is not list
            or any(type(flag) is not str for flag in flags)
            or flags != sorted(set(flags))
            or not set(flags) <= ECONOMIC_FLAGS | {LEGACY_FLAG}
            or type(event["legacy_unverified_count"]) is not int
            or not 0 <= event["legacy_unverified_count"] <= MAX_EVENTS
            or type(event["duplicate_count"]) is not int
            or not 0 <= event["duplicate_count"] < seq
            or type(event["witnesses"]) is not list
            or len(event["witnesses"]) > MAX_WITNESSES
        ):
            raise ValueError("invalid strict evidence record")
        if (
            (LEGACY_FLAG in flags) != (event["legacy_unverified_count"] > 0)
            or bool(set(flags) & ECONOMIC_FLAGS) != (event["duplicate_count"] > 0)
            or len(event["witnesses"]) != min(event["duplicate_count"], MAX_WITNESSES)
        ):
            raise ValueError("inconsistent strict evidence flags")
        duplicate_count, reasons, witnesses = _indexed_duplicates(event["identity"], identity_index, prior_by_seq)
        if (
            event["duplicate_count"] != duplicate_count
            or set(flags) & ECONOMIC_FLAGS != reasons
            or event["witnesses"] != witnesses
        ):
            raise ValueError("strict duplicate witness/history mismatch")
        key = (scope, arena_seq)
        if key in out:
            raise ValueError("duplicate strict arena link")
        out[key] = event, checksum
        prior_by_seq[seq] = event
        _index_identity(identity_index, event["identity"], seq)
        parent = checksum
    if len(out) != count:
        raise ValueError("strict evidence count mismatch")
    return out


def _attach_report(legacy_report, event):
    report = dict(legacy_report)
    report["schema"] = "evoquant.registered-arena-strict/1"
    report["evidence_audit"] = event
    report["independence_verified"] = False
    if event["flags"]:
        report["decision"] = "retain_baseline"
        report["reasons"] = sorted(set(report["reasons"] + event["flags"]))
    report["automatic_deployment"] = False
    report["execution_enabled"] = False
    del report["receipt_id"]
    report["receipt_id"] = digest(encoded(report))
    return report


def register_in_transaction(db, data, legacy_report):
    """Append a sidecar only after normal arena registration in same transaction."""
    entry = legacy_report["registration"]
    scope, arena_seq = entry["scope"], entry["seq"]
    identity = economic_identity(data)
    _check_identity(identity)
    db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        seq INTEGER NOT NULL PRIMARY KEY, scope TEXT NOT NULL, arena_seq INTEGER NOT NULL,
        payload TEXT NOT NULL, checksum TEXT NOT NULL, UNIQUE(scope,arena_seq))""")
    arena_count = db.execute("SELECT COUNT(*) FROM arena_events").fetchone()[0]
    if arena_count > MAX_EVENTS:
        raise ValueError("strict evidence registry exceeds bound; use separately scoped archive")
    entries = _entries(db)
    key = (scope, arena_seq)
    saved = entries.get(key)
    if saved:
        if saved[0]["identity"] != identity:
            raise ValueError("conflicting strict evidence for same frozen arena receipt")
        return _attach_report(legacy_report, saved[0])
    linked = db.execute("SELECT payload,checksum FROM arena_events WHERE scope=? AND seq=?", key).fetchone()
    if linked is None:
        raise ValueError("missing linked arena event")
    arena_event = _linked_arena(*linked, scope, arena_seq)
    if arena_event["receipt"] != entry["receipt"] or arena_event["freeze_id"] != entry["freeze_id"]:
        raise ValueError("strict current arena receipt mismatch")
    # Existing legacy rows have no exact path fingerprint. This is an explicit
    # incomplete-history veto rather than silently certifying a migrated db.
    legacy_unverified = arena_count - len(entries) - 1
    if legacy_unverified < 0:
        raise ValueError("strict registry link count mismatch")
    flags = set()
    if legacy_unverified:
        flags.add(LEGACY_FLAG)
    witnesses = []
    duplicate_count = 0
    parent = None
    for other, checksum in entries.values():
        parent = checksum
        reasons = _matches(identity, other["identity"])
        if reasons:
            duplicate_count += 1
            flags.update(reasons)
            if len(witnesses) < MAX_WITNESSES:
                witnesses.append(
                    {"strict_seq": other["seq"], "arena_receipt": other["arena_receipt"], "reasons": sorted(reasons)}
                )
    event = {
        "schema": SCHEMA,
        "seq": len(entries) + 1,
        "parent": parent,
        "scope": scope,
        "arena_seq": arena_seq,
        "arena_receipt": entry["receipt"],
        "freeze_id": entry["freeze_id"],
        "arena_checksum": linked[1],
        "identity": identity,
        "legacy_unverified_count": legacy_unverified,
        "duplicate_count": duplicate_count,
        "witnesses": witnesses,
        "flags": sorted(flags),
        "registry_order_only": True,
        "external_independence_verified": False,
        "training_allowed": False,
        "automatic_deployment": False,
    }
    raw = encoded(event)
    db.execute(f"INSERT INTO {TABLE} VALUES (?,?,?,?,?)", (event["seq"], scope, arena_seq, raw.decode(), digest(raw)))
    return _attach_report(legacy_report, event)


def review_status(db):
    # Read-only, missing sidecar means all matching legacy rows unverified.
    if db.execute("SELECT COUNT(*) FROM arena_events").fetchone()[0] > MAX_EVENTS:
        raise ValueError("strict evidence registry exceeds bound")
    return {key: event for key, (event, _) in _entries(db).items()}
