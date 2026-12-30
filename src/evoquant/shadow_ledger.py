"""Local, append-only shadow monitoring events. No model promotion or execution."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .financial_shadow import study
from .report import digest, encoded


def track(data, path, *, resume=False):
    if type(resume) is not bool:
        raise ValueError("explicit review required")
    report = study(data)
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("regular local ledger required")
    req = report["request"]
    scope = digest(
        encoded(
            [
                report["dataset_kind"],
                report["source"],
                report["model"],
                req["market"],
                req["instrument"],
                req["horizon_minutes"],
            ]
        )
    )
    bars = data["bars"]
    contract = digest(encoded([data["train_size"], report["estimated_cost_bps"]]))
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS shadow_events (
            scope TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL,
            checksum TEXT NOT NULL, PRIMARY KEY(scope, seq))""")
        previous = None
        parent = None
        for seq, payload, checksum in db.execute(
            "SELECT seq,payload,checksum FROM shadow_events WHERE scope=? ORDER BY seq", (scope,)
        ):
            if digest(payload.encode()) != checksum:
                raise ValueError("ledger checksum mismatch")
            entry = json.loads(payload)
            if (
                entry["scope"] != scope
                or entry["parent"] != parent
                or entry["seq"] != seq
                or seq != (previous["seq"] + 1 if previous else 1)
            ):
                raise ValueError("broken monitoring history")
            previous, parent = entry, checksum

        paused_at = None
        pause_reasons = []
        duplicate = False
        if previous:
            n = previous["count"]
            if previous["contract"] != contract or digest(encoded(bars[:n])) != previous["series"]:
                raise ValueError("monitor requires unchanged history, training split and cost")
            same = previous["receipt"] == report["receipt_id"]
            if len(bars) <= n and not same:
                raise ValueError("stale or conflicting monitoring receipt")
            paused_at = previous["paused_at"]
            pause_reasons = previous["pause_reasons"]
            duplicate = same and (not resume or previous["action"] == "resume")

        if duplicate:
            event = previous
        else:
            action = "observe"
            if resume:
                if (
                    paused_at is None
                    or len(bars) - paused_at < 8
                    or report["disposition"] != "shadow_only"
                    or not report["holdout"]["signals"]
                    or report["monitor"]["recent"]["signals"] == 0
                ):
                    raise ValueError("resume requires a pause and eight fresh passing observations with signals")
                paused_at, pause_reasons, action = None, [], "resume"
            elif report["monitor"]["status"] == "paused":
                paused_at, pause_reasons, action = len(bars), report["monitor"]["reasons"], "pause"
            event = {
                "scope": scope,
                "seq": previous["seq"] + 1 if previous else 1,
                "parent": parent,
                "receipt": report["receipt_id"],
                "contract": contract,
                "as_of": req["as_of"],
                "series": report["series_sha256"],
                "count": len(bars),
                "action": action,
                "paused_at": paused_at,
                "pause_reasons": pause_reasons,
            }
            raw = encoded(event)
            db.execute("INSERT INTO shadow_events VALUES (?,?,?,?)", (scope, event["seq"], raw.decode(), digest(raw)))

    report["ledger"] = event
    if event["paused_at"] is not None:
        report["reasons"] = sorted(set(report["reasons"] + ["persistent_pause"]))
        report.update(disposition="abstain", route="slow_research_requested")
    report["schema"] = "evoquant.financial-shadow-monitor/1"
    del report["receipt_id"]
    report["receipt_id"] = digest(encoded(report))
    return report
