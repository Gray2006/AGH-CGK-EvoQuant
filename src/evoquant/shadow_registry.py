"""Local retrospective experiment history. No assertion of external pre-registration."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .financial_cognition import _time
from .report import digest, encoded
from .shadow_arena import arena


def _events(db, scope):
    parent = None
    query = "SELECT seq,payload,checksum FROM arena_events WHERE scope=? ORDER BY seq"
    for index, (seq, payload, checksum) in enumerate(db.execute(query, (scope,)), 1):
        if digest(payload.encode()) != checksum:
            raise ValueError("arena registry checksum mismatch")
        event = json.loads(payload)
        if seq != index or event["seq"] != seq or event["scope"] != scope or event["parent"] != parent:
            raise ValueError("broken arena registry chain")
        yield event, checksum
        parent = checksum


def _conflicts(current, previous):
    # Return intervals are open on the left. Adjacent runs can share a boundary price.
    start, split, end = current
    old_start, old_split, old_end = previous
    if max(split, old_split) < min(end, old_end):
        yield "holdout_reused"
    if max(start, old_split) < min(split, old_end):
        yield "prior_holdout_in_training"
    if max(split, old_start) < min(end, old_split):
        yield "prior_training_in_holdout"


def register(data, path, *, strict_evidence=False):
    if type(strict_evidence) is not bool:
        raise ValueError("explicit strict evidence mode required")
    report = arena(data)
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("regular local registry required")
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if strict_evidence:
            from .shadow_independence import preflight_bound, register_in_transaction

            preflight_bound(db)
            return register_in_transaction(db, data, _register(db, data, report))
        registered = _register(db, data, report)
        return registered


def _register(db, data, report):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_calendar_events'").fetchone():
        raise ValueError("reference calendar audit ledger is not a model registry")
    req = report["request"]
    scope = digest(encoded([report["dataset_kind"], req["market"], req["instrument"].casefold()]))
    bars = data["bars"]
    bounds = [_time(bars[i]["at"]).isoformat(timespec="microseconds") for i in (0, data["train_size"] - 1, -1)]
    db.execute("""CREATE TABLE IF NOT EXISTS arena_events (
        scope TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL,
        checksum TEXT NOT NULL, PRIMARY KEY(scope,seq))""")
    saved = parent = None
    count = total = overlaps = 0
    reasons = set()
    for prior, parent in _events(db, scope):
        count += 1
        total += prior["trial_count"]
        if prior["receipt"] == report["receipt_id"]:
            saved = prior
        conflict = set(_conflicts(bounds, prior["bounds"]))
        if conflict:
            overlaps += 1
            reasons.update(conflict)
    if saved is None:
        saved = {
            "seq": count + 1,
            "parent": parent,
            "scope": scope,
            "bounds": bounds,
            "receipt": report["receipt_id"],
            "freeze_id": report["freeze_id"],
            "trial_count": report["trial_count"],
            "total_trials": total + report["trial_count"],
            "overlaps": overlaps,
            "flags": sorted(reasons),
            "challenger": report["frozen"]["challenger"],
            "trials": report["trials"],
            "original_decision": report["decision"],
            "original_reasons": report["reasons"],
        }
        payload = encoded(saved)
        db.execute(
            "INSERT INTO arena_events VALUES (?,?,?,?)", (scope, saved["seq"], payload.decode(), digest(payload))
        )
    report["schema"] = "evoquant.registered-arena/1"
    report["registration"] = {k: v for k, v in saved.items() if k != "trials"}
    report["independence_verified"] = False
    if saved["flags"]:
        report["decision"] = "retain_baseline"
        report["reasons"] = sorted(set(report["reasons"] + saved["flags"]))
    del report["receipt_id"]
    report["receipt_id"] = digest(encoded(report))
    return report


def review(data, path, *, strict_evidence=False):
    """Read historical diagnostics only. Never feed holdout labels back into fitting."""
    if type(strict_evidence) is not bool:
        raise ValueError("explicit strict evidence mode required")
    from .financial_cognition import evaluate

    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("请先在影子模型竞技场登记实验")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if strict_evidence:
            from .shadow_independence import review_status

            # One read-only SQLite snapshot for sidecar and arena history.
            db.execute("BEGIN")
            return _review(db, evaluate(data["cognition"]), strict_records=review_status(db))
        return _review(db, evaluate(data["cognition"]))


def _review(db, reference, *, strict_records=None):
    from collections import Counter
    from datetime import timedelta

    from .shadow_arena import NAMES

    req = reference["request"]
    scope = digest(encoded([reference["dataset_kind"], req["market"], req["instrument"].casefold()]))
    cutoff = _time(req["as_of"])
    period = timedelta(minutes=req["horizon_minutes"])
    issues = Counter()
    strict_issues = Counter()
    failures = {name: Counter() for name in NAMES[1:]}
    examples = {}
    counts = Counter()
    selected = Counter()
    for event, _ in _events(db, scope):
        _, start, end = map(_time, event["bounds"])
        trials = event["trials"]
        if end > cutoff or end - start != period * trials["baseline"]["holdout"]["count"]:
            continue
        counts["matched"] += 1
        if event["flags"]:
            counts["overlap"] += 1
            continue
        if strict_records is not None:
            strict = strict_records.get((scope, event["seq"]))
            if strict is None or strict["flags"]:
                counts["strict_excluded"] += 1
                strict_issues.update(strict["flags"] if strict is not None else ["legacy_economic_event_unverified"])
                continue
        counts["included"] += 1
        if event["challenger"]:
            selected[event["challenger"]] += 1
        issues.update(event["original_reasons"])
        for name, tally in failures.items():
            trial = trials[name]
            if not trial["reasons"]:
                continue
            tally.update(trial["reasons"])
            counts[name] += 1
            if name not in examples or end > _time(examples[name]["through"]):
                examples[name] = {
                    "seq": event["seq"],
                    "through": event["bounds"][2],
                    "receipt": event["receipt"],
                    "reasons": trial["reasons"],
                    "holdout": trial["holdout"],
                    "recent": trial["recent"],
                    "baseline": trials["baseline"]["holdout"],
                }
    checks = {
        "insufficient_support": "检查训练分组覆盖，补充未用于留出的训练样本",
        "holdout_no_brier_gain": "复核留出概率分组与同期基准",
        "recent_no_brier_gain": "检查近期概率误差与状态变化",
        "holdout_no_cost_gain": "核对信号次数、双倍成本和同期基准",
        "recent_no_cost_gain": "核对近期信号与双倍成本",
    }
    experts = {}
    for name, tally in failures.items():
        experts[name] = {
            "selected": selected[name],
            "failed": counts[name],
            "issues": dict(tally),
            "review_checks": [checks[key] for key in checks if tally[key]],
            "latest_failure": examples.get(name),
        }
    result = {
        "schema": "evoquant.shadow-review/1",
        "request": req,
        "dataset_kind": reference["dataset_kind"],
        "matched": counts["matched"],
        "included": counts["included"],
        "overlap_excluded": counts["overlap"],
        "decision_reasons": dict(issues),
        "experts": experts,
        "training_allowed": False,
        "execution_enabled": False,
        "automatic_deployment": False,
        "independence_verified": False,
    }
    if strict_records is not None:
        result["schema"] = "evoquant.shadow-review-strict/1"
        result["strict_evidence_excluded"] = counts["strict_excluded"]
        result["strict_evidence_reasons"] = dict(strict_issues)
        result["external_independence_verified"] = False
    result["receipt_id"] = digest(encoded(result))
    return result
