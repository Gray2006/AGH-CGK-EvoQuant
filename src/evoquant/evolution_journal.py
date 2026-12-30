"""Append-only research learning: freeze today, resolve only later mature sessions.

No background broker, account, model, or live execution access. The caller must
supply the same market profile and an unchanged, extended local daily archive.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .factor_mining import mine
from .report import digest, encoded
from .strategy_evolution import _segment, compare, next_catalog
from .strategy_research import _identity

SCHEMA = "evoquant.evolution-journal/1"
MAX_GENERATIONS = 32


def _decimal(value):
    return None if value is None else format(value.normalize(), "f")


def _prefix(market, n):
    rows = []
    for b, rules, times in zip(
        market.snapshot.bars[:n], market.execution.sessions[:n], market.sessions[:n], strict=True
    ):
        rows.append(
            [
                str(b.day),
                _decimal(b.open),
                _decimal(b.close),
                b.volume,
                b.tradable,
                rules.buy_allowed,
                rules.sell_allowed,
                _decimal(rules.lower_price),
                _decimal(rules.upper_price),
                *times,
            ]
        )
    return digest(encoded(rows))


def _stamp(body):
    return {**body, "sha256": digest(encoded(body))}


def _check(record):
    if not isinstance(record, dict) or record.get("sha256") != digest(
        encoded({k: v for k, v in record.items() if k != "sha256"})
    ):
        raise ValueError("learning receipt integrity mismatch")


def _freeze(market, config, plan, n, previous, prior, incumbent, frozen_at):
    training = _segment(market.snapshot, market, n - plan["train"], n)
    report = mine(training[0], next_catalog(prior), config, source="market_profile", market=training[1])
    return _stamp(
        {
            "kind": "frozen",
            "frozen_at": frozen_at,
            "previous": previous,
            "cutoff_count": n,
            "cutoff": str(market.snapshot.bars[n - 1].day),
            "prefix_sha256": _prefix(market, n),
            "training": report,
            "challenger": report["selected_spec"],
            "incumbent_before": incumbent,
        }
    )


def _resolve(market, config, plan, frozen):
    start = frozen["cutoff_count"] + plan["gap"]
    stop = start + plan["test"]
    evaluation = _segment(market.snapshot, market, start, stop)
    return _stamp(
        {
            "kind": "evaluated",
            "previous": frozen["sha256"],
            "prefix_count": stop,
            "prefix_sha256": _prefix(market, stop),
            "evaluate_from": str(evaluation[0].bars[0].day),
            "evaluate_through": str(evaluation[0].bars[-1].day),
            "sessions_after_freeze_clock": market.sessions[start][0] > frozen["frozen_at"],
            **compare(evaluation, config, frozen["incumbent_before"], frozen["challenger"]),
        }
    )


def _archive_binding(market, receipt):
    from .archive_learning import SCHEMA as ARCHIVE_SCHEMA

    if (
        type(receipt) is not dict
        or receipt.get("schema") != ARCHIVE_SCHEMA
        or receipt.get("receipt_sha256") != digest(encoded({k: v for k, v in receipt.items() if k != "receipt_sha256"}))
    ):
        raise ValueError("invalid archive input receipt")
    dates = [str(b.day) for b in market.snapshot.bars]
    captures = receipt.get("captures")
    if (
        receipt.get("symbol") != market.profile.instrument
        or receipt.get("source") != market.profile.data_source
        or receipt.get("profile_sha256") != market.profile_sha256
        or receipt.get("market_csv_sha256") != digest(market.snapshot.raw)
        or type(captures) is not list
        or len(captures) != len(dates) + 1
        or any(type(r) is not dict for r in captures)
        or [r.get("session") for r in captures] != [receipt.get("anchor"), *dates]
        or receipt.get("session") != dates[-1]
        or receipt.get("learning_sessions") != len(dates)
    ):
        raise ValueError("archive receipt differs from exact learning input")
    import re

    if any(type(r) is not dict or not re.fullmatch(r"[a-f0-9]{64}", r.get("capture_sha256", "")) for r in captures):
        raise ValueError("invalid immutable capture identity")
    return {k: receipt[k] for k in ("schema", "symbol", "dataset_kind", "source", "roster_source", "anchor")}, captures


def advance(db_path: Path, market, config, *, train=80, test=40, gap=1, archive_receipt=None):
    """One exclusive atomic transition. Duplicate uploads do not spend a generation."""
    _identity(market.snapshot, config, "market_profile", market)
    if any(type(x) is not int for x in (train, test, gap)) or not (
        60 <= train <= 240 and 22 <= test <= 120 and 1 <= gap <= 30
    ):
        raise ValueError("invalid bounded continuous learning plan")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("learning journal must be a regular local file")
    n = len(market.snapshot.bars)
    if n < train:
        raise ValueError("not enough closed training sessions")
    if datetime.fromisoformat(market.sessions[-1][1]) > datetime.now(UTC):
        raise ValueError("archive includes a future or not-yet-closed session")
    plan = {"train": train, "test": test, "gap": gap}
    scope = encoded([market.profile.market, market.profile.instrument, market.profile.currency]).decode()
    provenance, captures = _archive_binding(market, archive_receipt) if archive_receipt is not None else (None, None)
    identity = _stamp(
        {
            "schema": SCHEMA,
            "engine": ENGINE_CONTRACT_VERSION,
            "profile_sha256": market.profile_sha256,
            "profile_source_kind": market.profile.source_kind,
            "config": asdict(config),
            "plan": plan,
            "scope": scope,
            **({"archive_contract": provenance} if provenance else {}),
        }
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("CREATE TABLE IF NOT EXISTS evolution (scope TEXT PRIMARY KEY, payload BLOB NOT NULL)")
            row = db.execute("SELECT payload FROM evolution WHERE scope=?", (scope,)).fetchone()
            state = json.loads(row[0]) if row else {"identity": identity, "history": [], "pending": None}
            if state["identity"] != identity:
                raise ValueError("market profile, risk rules or plan differs; no silent learning reset")
            prior_captures = state.get("archive_captures")
            if (
                captures is not None
                and row is not None
                and (type(prior_captures) is not list or captures[: len(prior_captures)] != prior_captures)
            ):
                raise ValueError("immutable archive capture provenance changed or truncated")
            history = state["history"]
            pending = state["pending"]
            if not isinstance(history, list) or len(history) > MAX_GENERATIONS:
                raise ValueError("invalid learning generation history")
            previous = identity["sha256"]
            incumbent = None
            prior = None
            last_evaluated_count = 0
            for pair in history:
                f, e = pair["frozen"], pair["evaluation"]
                _check(f)
                _check(e)
                if f["previous"] != previous or f["incumbent_before"] != incumbent or e["previous"] != f["sha256"]:
                    raise ValueError("learning chain mismatch")
                if e["prefix_count"] > n or e["prefix_sha256"] != _prefix(market, e["prefix_count"]):
                    raise ValueError("archive truncated, changed, or overlaps committed observations")
                if (
                    f["cutoff_count"] < last_evaluated_count
                    or f["cutoff_count"] < train
                    or _freeze(market, config, plan, f["cutoff_count"], previous, prior, incumbent, f["frozen_at"]) != f
                    or _resolve(market, config, plan, f) != e
                ):
                    raise ValueError("committed learning generation does not reproduce")
                last_evaluated_count = e["prefix_count"]
                previous, prior, incumbent = e["sha256"], f["training"], e["incumbent_after"]
            if pending is not None:
                _check(pending)
                cutoff = pending["cutoff_count"]
                if (
                    pending["previous"] != previous
                    or pending["incumbent_before"] != incumbent
                    or cutoff < max(train, last_evaluated_count)
                    or cutoff > n
                    or pending["prefix_sha256"] != _prefix(market, cutoff)
                ):
                    raise ValueError("frozen training prefix or chain changed")
                # Independently re-mine the exact frozen training record before any resolution.
                if _freeze(market, config, plan, cutoff, previous, prior, incumbent, pending["frozen_at"]) != pending:
                    raise ValueError("frozen learning candidate does not reproduce")
            resolved = False
            if pending is not None and n >= pending["cutoff_count"] + gap + test:
                evaluation = _resolve(market, config, plan, pending)
                history.append({"frozen": pending, "evaluation": evaluation})
                previous, prior, incumbent = evaluation["sha256"], pending["training"], evaluation["incumbent_after"]
                pending = None
                resolved = True
            if pending is None and len(history) < MAX_GENERATIONS:
                pending = _freeze(
                    market,
                    config,
                    plan,
                    n,
                    previous,
                    prior,
                    incumbent,
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
            state = {"identity": identity, "history": history, "pending": pending}
            if captures is not None:
                state["archive_captures"] = captures
            db.execute(
                "INSERT INTO evolution VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET payload=excluded.payload",
                (scope, encoded(state)),
            )
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    remaining = max(0, pending["cutoff_count"] + gap + test - n) if pending else 0
    return {
        "schema": SCHEMA,
        "scope": json.loads(scope),
        "source_kind": market.profile.source_kind,
        "status": "waiting_for_mature_sessions" if pending else "bounded_generation_limit",
        "remaining_sessions": remaining,
        "session": str(market.snapshot.bars[-1].day),
        "completed_generations": len(history),
        "resolved_this_call": resolved,
        "replayed_state": row is not None and not resolved and (captures is None or captures == prior_captures),
        "research_incumbent": incumbent,
        "pending_challenger": pending["challenger"] if pending else None,
        "pending_cutoff": pending["cutoff"] if pending else None,
        "pending_sha256": pending["sha256"] if pending else None,
        "frozen_at": pending["frozen_at"] if pending else None,
        "chain_sha256": previous,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "folds": [
            {
                **pair["evaluation"],
                "train_through": pair["frozen"]["cutoff"],
                "challenger": pair["frozen"]["challenger"],
            }
            for pair in history
        ],
        "journal": state,
        "warning": "Local declared archive only; not external vintage or real exchange certification. Changes affect research state only, not orders, cash, fills, holdings or an existing paper account.",
    }


def export_report(folder: Path, result: dict) -> Path:
    """Immutable receipt: retry after a committed transaction returns same bytes."""
    import os
    from tempfile import NamedTemporaryFile

    raw = encoded({k: v for k, v in result.items() if k not in {"resolved_this_call", "replayed_state"}})
    if len(raw) > 100 << 20:
        raise ValueError("learning receipt exceeds report bound")
    path = folder / ("evolution-receipt-" + digest(raw) + ".json")
    if path.is_symlink():
        raise ValueError("learning receipt redirected")
    if path.exists():
        if not path.is_file() or path.stat().st_size != len(raw) or path.read_bytes() != raw:
            raise ValueError("existing learning receipt differs")
        return path
    temp = None
    try:
        with NamedTemporaryFile(dir=folder, prefix="evolution-", suffix=".part", delete=False) as f:
            temp = Path(f.name)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != len(raw) or path.read_bytes() != raw:
                raise ValueError("existing learning receipt differs") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return path
