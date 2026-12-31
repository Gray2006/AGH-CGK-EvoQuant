"""Opt-in, local-only recurring shadow cycles for Studio and headless hosts."""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .financial_cognition import read
from .financial_shadow import _context
from .report import digest, encoded
from .research_dispatch import _cycle, _cycle_store, _storage

logger = logging.getLogger(__name__)


@contextmanager
def _store(workspace, write=False):
    path = _storage(workspace) / "shadow-service.sqlite"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("invalid service database")
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        if write:
            db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS service(id INTEGER PRIMARY KEY, state TEXT NOT NULL, latest TEXT)")
        row = db.execute("SELECT state FROM service WHERE id=1").fetchone()
        state = (
            json.loads(row[0]) if row else {"enabled": False, "status": "disabled", "next": 0, "runs": 0, "failures": 0}
        )
        yield db, state
        if write:
            db.execute(
                """INSERT INTO service(id,state) VALUES(1,?)
                       ON CONFLICT(id) DO UPDATE SET state=excluded.state""",
                (json.dumps(state),),
            )


def _public(state):
    return {
        "schema": "evoquant.shadow-service/1",
        **{k: v for k, v in state.items() if k != "path"},
        "execution_enabled": False,
        "automatic_deployment": False,
    }


def status(workspace):
    with _store(workspace) as (_, state):
        return _public(state)


def latest(workspace):
    with _store(workspace) as (db, state):
        row = db.execute("SELECT latest FROM service WHERE id=1").fetchone()
        if not row or not row[0]:
            raise ValueError("no successful cycle available")
        report = json.loads(row[0])
        if (
            digest(encoded({k: v for k, v in report.items() if k != "receipt_id"})) != state["receipt"]
            or report["receipt_id"] != state["receipt"]
        ):
            raise ValueError("invalid stored cycle")
        return report


def _load(path):
    if path.suffix.lower() != ".json" or path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("expected a direct local JSON file")
    return read(path)


def _scope(data):
    reference, source, _, size, _, _ = _context(data)
    req = reference["request"]
    return [
        reference["dataset_kind"],
        source,
        req["market"],
        req["instrument"],
        req["horizon_minutes"],
        size,
        data["cognition"]["risk"]["estimated_cost_bps"],
    ]


def enable(workspace, source, interval=300, budget=3):
    if type(interval) is not int or not 10 <= interval <= 86400 or type(budget) is not int or not 0 <= budget <= 3:
        raise ValueError("interval 10..86400 seconds, budget 0..3")
    path = Path(source).absolute()
    data = _load(path)
    scope = _scope(data)
    with _store(workspace, True) as (db, state):
        if state.get("path") != str(path) or state.get("scope") != scope:
            state.clear()
            state["runs"] = 0
            db.execute("UPDATE service SET latest=NULL")
        state.setdefault("counted_since", int(time.time()))
        state.update(
            scope=scope,
            path=str(path),
            source_file=path.name,
            interval=interval,
            budget=budget,
            enabled=True,
            status="scheduled",
            next=0,
            failures=0,
            error=None,
        )
        return _public(state)


def disable(workspace):
    with _store(workspace, True) as (_, state):
        state.update(enabled=False, status="disabled", next=0)
        return _public(state)


def tick(workspace):
    current = status(workspace)
    if not current["enabled"] or current["next"] > time.time():
        return current
    # The two research ledgers and the service checkpoint must commit together.
    with _cycle_store(workspace, service=True) as db:
        row = db.execute("SELECT state FROM scheduler.service WHERE id=1").fetchone()
        if row is None:
            raise ValueError("missing scheduler checkpoint")
        state = json.loads(row[0])
        now = int(time.time())
        if not state["enabled"] or now < state["next"]:
            return _public(state)
        state.setdefault("counted_since", now)
        state["checked"] = now
        db.execute("SAVEPOINT observation")
        try:
            data = _load(Path(state["path"]))
            fingerprint = digest(encoded(data))
            if fingerprint == state.get("fingerprint"):
                state["status"] = "unchanged"
                state["skipped"] = state.get("skipped", 0) + 1
            else:
                if _scope(data) != state["scope"]:
                    raise ValueError("source scope changed")
                result = _cycle(data, workspace, state["budget"], transaction=db)
                db.execute("UPDATE scheduler.service SET latest=? WHERE id=1", (json.dumps(result),))
                state.update(
                    status="completed",
                    runs=state["runs"] + 1,
                    fingerprint=fingerprint,
                    receipt=result["receipt_id"],
                    decision=result["decision"],
                    as_of=result["request"]["as_of"],
                    completed=int(time.time()),
                    reasons=result["reasons"],
                )
            if state.pop("recovery_pending", False):
                state["recoveries"] = state.get("recoveries", 0) + 1
            state.update(failures=0, error=None)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, OverflowError, RecursionError) as error:
            db.execute("ROLLBACK TO observation")
            state["failures"] += 1
            state["failed_checks"] = state.get("failed_checks", 0) + 1
            state["recovery_pending"] = True
            state.update(status="retry", error=type(error).__name__)
        db.execute("RELEASE observation")
        delay = min(86400, state["interval"] * 2 ** min(state["failures"], 5))
        state["next"] = int(time.time()) + delay
        db.execute("UPDATE scheduler.service SET state=? WHERE id=1", (json.dumps(state),))
        return _public(state)


class Worker:
    def __init__(self, workspace):
        self.workspace = workspace
        self.stop = threading.Event()
        self.wake = threading.Event()

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            delay = 30
            try:
                if not (Path(self.workspace) / "studio2-managed" / "shadow-service.sqlite").exists():
                    self.wake.wait(delay)
                    continue
                current = status(self.workspace)
                if current["enabled"]:
                    if current["next"] <= time.time():
                        current = tick(self.workspace)
                        logger.info("shadow cycle %s runs=%s", current["status"], current["runs"])
                    delay = max(1, min(30, current["next"] - time.time()))
            except (OSError, ValueError, sqlite3.Error):
                logger.exception("shadow scheduler unavailable")
            self.wake.wait(delay)

    def close(self):
        self.stop.set()
        self.wake.set()
