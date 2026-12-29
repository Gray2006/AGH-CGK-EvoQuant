"""Frozen, chronological paired review and degradation checks using real CGK.

With CGK 1.2.0 pinned, read scoped receipt rows for crash recovery, never
modify its tables directly. The host owns financial metrics and hard risk stops.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .data import FIELDS, Snapshot, parse, synthetic
from .engine import Config, Strategy, run
from .report import encoded
from .research import DEFAULT_CONFIG, audit_screening, research, subset

GOAL = "trend-window-review-v1"
RETURN_HURDLE = Decimal("0.001")  # frozen engineering threshold, not investment advice


@contextmanager
def _db(path):
    with closing(sqlite3.connect(path)) as db, db:
        yield db


def _content(snapshot: Snapshot) -> tuple:
    # Ignore dates and decimal formatting for duplicate-price/volume-window detection.
    return tuple((b.open, b.close, b.volume, b.tradable) for b in snapshot.bars)


def _windows(study: Snapshot, review: Snapshot, monitoring: Snapshot, size: int) -> list:
    if type(size) is not int or not 41 <= size <= 250:
        raise ValueError("window size must be 41..250")
    if len(review.bars) != 8 * size or not size <= len(monitoring.bars) <= 16 * size:
        raise ValueError("need exactly eight review windows and 1..16 monitoring windows")
    if len(monitoring.bars) % size:
        raise ValueError("monitoring must contain whole windows")
    if not study.bars[-1].day < review.bars[0].day or not review.bars[-1].day < monitoring.bars[0].day:
        raise ValueError("study, review and monitoring dates must be strictly disjoint and chronological")
    windows = []
    seen = set()
    for phase, snapshot in (("review", review), ("monitor", monitoring)):
        for i in range(0, len(snapshot.bars), size):
            window = subset(snapshot, i, i + size)
            body = _content(window)
            if body in seen:
                raise ValueError("duplicate window content, including redated copies")
            seen.add(body)
            windows.append((phase, window, "eq-window:" + window.sha256))
    history = _content(study)
    if any(history[i : i + size] in seen for i in range(len(history) - size + 1)):
        raise ValueError("review or monitoring repeats discovery/holdout content")
    return windows


def _passed(metrics: dict, config: Config) -> bool:
    return (
        not metrics["risk_stopped"]
        and Decimal(metrics["net_return"]) >= RETURN_HURDLE
        and Decimal(metrics["max_drawdown"]) < Decimal(config.max_drawdown)
    )


def _pair_receipts(path, project, old, new, *, monitoring=False):
    # TaskLedger v1.2.0 has no public per-sample receipt reader. Scope this
    # compatibility read to the exact pinned schema and project/strategy pair.
    table = "monitoring" if monitoring else "trials"
    with _db(path) as db:
        return db.execute(
            f"SELECT sample,baseline,candidate FROM {table} "
            "WHERE project=? AND goal=? AND old=? AND new=? ORDER BY rowid",
            (project, GOAL, old, new),
        ).fetchall()


def _vote(row):
    return row["sample"], int(row["baseline_passed"]), int(row["candidate_passed"])


def validate(
    study: Snapshot,
    review: Snapshot,
    monitoring: Snapshot,
    db_path: Path,
    *,
    window_size: int = 60,
    budget_windows: int = 24,
    config: Config = DEFAULT_CONFIG,
    source: str = "user_csv",
    audit_existing: bool = False,
) -> dict:
    try:
        from agh_cgk.tasks import Task, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; install .[cgk] for validation") from exc

    if type(budget_windows) is not int or not 0 <= budget_windows <= 24:
        raise ValueError("window budget must be 0..24")
    if type(audit_existing) is not bool:
        raise ValueError("audit_existing must be boolean")
    if source not in {"user_csv", "synthetic_mechanism"}:
        raise ValueError("unknown validation source")
    if source == "synthetic_mechanism":
        a, b = mechanism_data()
        if (study.raw, review.raw, monitoring.raw) != (synthetic().raw, a.raw, b.raw):
            raise ValueError("synthetic mechanism source does not match built-in fixtures")
    windows = _windows(study, review, monitoring, window_size)
    if not db_path.is_file() or db_path.is_symlink():
        raise ValueError("finish the training study in an existing local database first")
    # The validation budget must never implicitly finish a missing training
    # holdout. Require its already committed receipt before calling research.
    with _db(db_path) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='eq_final'").fetchone()
        if not exists or not db.execute("SELECT 1 FROM eq_final WHERE id=1").fetchone():
            raise ValueError("finish the training study and holdout first")
    screened = research(study, db_path, config=config, budget=0)
    if screened["new_training_backtests"] or screened["new_holdout_backtests"]:
        raise ValueError("validation must not run additional training or holdout evaluations")
    if screened["status"] != "screened":
        raise ValueError("finish the training study first")
    audited_screening = audit_screening(study, db_path, config, screened) if audit_existing else 0
    selected = screened["holdout"]["selected_lookback"]
    if selected is None or selected == 20:
        raise ValueError("training did not nominate a distinct candidate")
    if not _passed(screened["holdout"]["metrics"]["candidate"], config):
        raise ValueError("candidate failed the original holdout; do not reuse it")
    old, new = "trend-v1-lookback20", f"trend-v1-lookback{selected}"
    project = screened["project"]
    identity = {
        "schema": "evoquant.window-review/1",
        "study": screened["identity"],
        "source": source,
        "review_sha256": review.sha256,
        "monitoring_sha256": monitoring.sha256,
        "window_size": window_size,
        "baseline": old,
        "candidate": new,
        "return_hurdle": str(RETURN_HURDLE),
        "windows": [
            {"phase": phase, "sample": sample, "start": str(w.bars[0].day), "end": str(w.bars[-1].day)}
            for phase, w, sample in windows
        ],
    }
    # Freeze all evaluation inputs before seeing any new outcomes.
    metadata = encoded(identity).decode()
    with _db(db_path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS eq_review_manifest (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS eq_review_windows (idx INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        saved = db.execute("SELECT body FROM eq_review_manifest WHERE id=1").fetchone()
        if saved is None:
            db.execute("INSERT INTO eq_review_manifest VALUES(1,?)", (metadata,))
        elif saved[0] != metadata:
            raise ValueError("validation plan already frozen; cannot replace review or monitoring data")
        saved_rows = {i: json.loads(raw) for i, raw in db.execute("SELECT idx,body FROM eq_review_windows")}
    if sorted(saved_rows) != list(range(len(saved_rows))) or len(saved_rows) > len(windows):
        raise ValueError("noncontiguous validation journal")
    audited = 0
    for idx, row in saved_rows.items():
        phase, w, sample = windows[idx]
        if (
            row["phase"] != phase
            or row["sample"] != sample
            or row["input_sha256"] != w.sha256
            or row["baseline_passed"] != _passed(row["baseline_metrics"], config)
            or row["candidate_passed"] != _passed(row["candidate_metrics"], config)
        ):
            raise ValueError("validation journal conflicts with frozen plan")
        if audit_existing:
            if row["baseline_metrics"] != run(w, config, Strategy("trend", 20))["metrics"] or (
                row["candidate_metrics"] != run(w, config, Strategy("trend", selected))["metrics"]
            ):
                raise ValueError("recomputed window metrics differ from journal")
            audited += 1
    ledger = TaskLedger(db_path)
    review_receipts = _pair_receipts(db_path, project, old, new)
    monitor_receipts = _pair_receipts(db_path, project, old, new, monitoring=True)
    if len(review_receipts) not in {0, 4, 8} or len(monitor_receipts) > len(windows) - 8:
        raise ValueError("invalid CGK receipt count")
    for receipts, start in ((review_receipts, 0), (monitor_receipts, 8)):
        for offset, receipt in enumerate(receipts):
            row = saved_rows.get(start + offset)
            if row is None or tuple(receipt) != _vote(row):
                raise ValueError("CGK receipt conflicts with host journal; stop without duplicate vote")
    executed = 0

    def assess(idx):
        nonlocal executed
        if idx in saved_rows:
            return saved_rows[idx]
        if executed >= budget_windows:
            return None
        phase, w, sample = windows[idx]
        a = run(w, config, Strategy("trend", 20))["metrics"]
        b = run(w, config, Strategy("trend", selected))["metrics"]
        row = {
            "phase": phase,
            "sample": sample,
            "input_sha256": w.sha256,
            "baseline_metrics": a,
            "candidate_metrics": b,
            "baseline_passed": _passed(a, config),
            "candidate_passed": _passed(b, config),
        }
        with _db(db_path) as db:
            db.execute("INSERT INTO eq_review_windows VALUES(?,?)", (idx, encoded(row).decode()))
        saved_rows[idx] = row
        executed += 1
        return row

    round_states = []
    performance = None
    status = "partial_review"
    for start in (0, 4):
        # CGK requires each batch to commit atomically. Partial host results
        # can survive interruption without opening the second batch early.
        rows = [assess(i) for i in range(start, start + 4)]
        if any(row is None for row in rows):
            break
        votes = [_vote(row) for row in rows]
        passed = all(row[2] for row in votes) and sum(not row[1] for row in votes) >= 3
        expected = ("pending" if start == 0 else "eligible") if passed else "rejected"
        if len(review_receipts) <= start:
            state = ledger.review(project, GOAL, old, new, [(s, bool(a), bool(b)) for s, a, b in votes])
            review_receipts = _pair_receipts(db_path, project, old, new)
            if state != expected or review_receipts[start : start + 4] != votes:
                raise ValueError("CGK review receipt mismatch")
        round_states.append(expected)
        if not passed:
            if len(review_receipts) > start + 4 or monitor_receipts or len(saved_rows) > start + 4:
                raise ValueError("later evidence exists after a rejected review")
            status = "review_rejected"
            break
    if round_states == ["pending", "eligible"]:
        performance = ledger.performance(project, GOAL, old, new)
        # Re-read previously committed monitor votes in order, never double-vote.
        status = "monitor_exhausted"
        for idx in range(8, len(windows)):
            row = assess(idx)
            if row is None:
                status = "partial_monitor"
                break
            vote = _vote(row)
            if idx - 8 >= len(monitor_receipts):
                if performance["state"] != "continue":
                    raise ValueError("monitoring after stopping state")
                recommendation = ledger.monitor(
                    Task(project, GOAL, vote[0]), old, new, baseline=bool(vote[1]), candidate=bool(vote[2])
                )
                monitor_receipts = _pair_receipts(db_path, project, old, new, monitoring=True)
                performance = ledger.performance(project, GOAL, old, new)
                if monitor_receipts[-1] != vote or recommendation != performance["recommended"]:
                    raise ValueError("CGK monitoring receipt mismatch")
            # At restart performance may already reflect later votes; do not
            # stop prematurely on an earlier cached intermediate observation.
            if row["candidate_metrics"]["risk_stopped"]:
                if len(monitor_receipts) != idx - 7 or len(saved_rows) != idx + 1:
                    raise ValueError("evidence exists after a hard risk stop")
                status = "host_risk_stop"
                break
            if idx - 7 >= len(monitor_receipts) and performance["state"] != "continue":
                if len(saved_rows) != idx + 1:
                    raise ValueError("evidence exists after stopping state")
                status = performance["state"]
                break
    elif monitor_receipts or len(saved_rows) > 8:
        raise ValueError("monitoring without two accepted reviews")
    return {
        "identity": identity,
        "status": status,
        "rounds": round_states,
        "review_votes": len(review_receipts),
        "monitor_votes": len(monitor_receipts),
        "new_window_pairs": executed,
        "new_backtests": executed * 2,
        "audited_existing_pairs": audited,
        "audit_backtests": audited * 2,
        "audit_screening_backtests": audited_screening,
        "audit_total_backtests": audited_screening + audited * 2,
        "windows": [saved_rows[i] for i in sorted(saved_rows)],
        "cgk_performance": performance,
        # The raw CGK recommendation is diagnostic. Only a fully evaluated,
        # non-stopped candidate is presented for external research review.
        "candidate_for_external_review": new if status == "monitor_exhausted" else None,
        "rollback_reference_for_revalidation": old if status == "rollback" else None,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Nonoverlapping windows, not statistical independence. No trading approval or profitability claim.",
    }


def mechanism_data() -> tuple[Snapshot, Snapshot]:
    """Intentionally constructed regression fixture, NOT a blind return benchmark.
    Earlier study selects lookback 5. Short cyclic panels favor it, then two
    different hostile panels reverse the pair. Third monitor panel must remain unused.
    """
    day = date(2022, 1, 3)

    def series(patterns):
        nonlocal day
        rows = [",".join(FIELDS)]
        for idx, (up, down) in enumerate(patterns):
            p = Decimal(101 + idx)
            seq = [1] * up + [-1] * down
            for i in range(60):
                while day.weekday() > 4:
                    day += timedelta(days=1)
                close = p + seq[i % len(seq)]
                rows.append(f"{day},{p},{close},100000,1")
                p = close
                day += timedelta(days=1)
        return parse(("\n".join(rows) + "\n").encode())

    return series([(5, 6), (6, 5), (6, 6), (7, 6), (7, 7), (8, 7), (8, 8), (9, 9)]), series([(3, 2), (4, 2), (9, 8)])
