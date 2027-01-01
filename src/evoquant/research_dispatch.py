"""Shared offline finance actions and transactional shadow research cycle."""

import sqlite3
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from .report import digest, encoded

CYCLE = "financial-shadow-cycle"
PURE = ("financial-cognition", "financial-cognition-stress", "financial-shadow-arena")
STATEFUL = ("financial-shadow-monitor", "financial-shadow-review", "financial-shadow-register")
ACTIONS = (*PURE, *STATEFUL, "financial-shadow-lab", CYCLE)
DESKTOP = tuple(a for a in ACTIONS if a != "financial-shadow-register")


def _storage(workspace):
    root = Path(workspace).resolve()
    folder = root / "studio2-managed"
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink() or folder.resolve().parent != root:
        raise ValueError("invalid research workspace")
    return folder


@contextmanager
def _cycle_store(workspace, *, service=False):
    folder = _storage(workspace)
    registry = folder / "shadow-arena.sqlite"
    monitor = folder / "shadow-monitor.sqlite"
    paths = [registry, monitor]
    if service:
        paths.append(folder / "shadow-service.sqlite")
    for path in paths:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("regular local ledger required")
    with closing(sqlite3.connect(registry, timeout=10)) as db, db:
        db.execute("ATTACH DATABASE ? AS monitor", (str(monitor),))
        if service:
            db.execute("ATTACH DATABASE ? AS scheduler", (str(paths[2]),))
        # Cross-database rollback requires on-disk rollback journals.
        for schema in ("main", "monitor", "scheduler") if service else ("main", "monitor"):
            if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] not in ("delete", "truncate", "persist"):
                raise ValueError("cycle requires rollback journals")
        db.execute("BEGIN IMMEDIATE")
        yield db


def _cycle(data, workspace, budget, *, transaction=None, strict_evidence=False):
    from .financial_shadow import _context, _study
    from .regime_research import compare
    from .research_models import diagnostics
    from .shadow_arena import _compare
    from .shadow_lab import _explore
    from .shadow_ledger import _track
    from .shadow_registry import _register, _review

    if type(budget) is not int or not 0 <= budget <= 3:
        raise ValueError("invalid exploration budget")
    context = _context(data)
    prices = []
    study = _study(data, context, collect_prices=prices)
    arena = _compare(data, study, prices=prices)
    with _cycle_store(workspace) if transaction is None else nullcontext(transaction) as db:
        if strict_evidence:
            from .shadow_independence import preflight_bound, register_in_transaction, review_status

            preflight_bound(db)
        tracked = _track(db, data, study.copy(), attached=True)
        registered = _register(db, data, arena)
        strict_blocked = False
        if strict_evidence:
            registered = register_in_transaction(db, data, registered)
            strict_blocked = bool(registered["evidence_audit"]["flags"])
            history = _review(db, context[0], strict_records=review_status(db))
        else:
            history = _review(db, context[0])
        entry = registered["registration"]
        paused = tracked["ledger"]["paused_at"] is not None
        skip = (
            "paused"
            if paused
            else "overlap"
            if entry["flags"]
            else "strict_evidence"
            if strict_blocked
            else "no_budget"
            if budget == 0
            else None
        )
        lab = None if skip else _explore(data, budget, context, prices=prices[: data["train_size"]])
        reasons = sorted(set(tracked["reasons"] + registered["reasons"]))
        decision = "paused" if paused else "retain_baseline" if reasons else "review_only"
        report = {
            "schema": "evoquant.shadow-cycle/1",
            "request": study["request"],
            "source": study["source"],
            "dataset_kind": study["dataset_kind"],
            "budget": budget,
            "decision": decision,
            "reasons": reasons,
            "stages": {
                "study": study["disposition"],
                "monitor": "paused" if paused else "observing",
                "registration": "overlap" if entry["flags"] else "recorded",
                "arena": registered["decision"],
                "review": "completed",
                "lab": skip or "completed",
            },
            "monitor": tracked,
            "arena": registered,
            "history": history,
            "lab": lab,
            "ensemble": compare(prices[: data["train_size"]], data["train_size"], study["estimated_cost_bps"])
            if lab and data["train_size"] >= 96
            else None,
            "diagnostics": diagnostics(prices[: data["train_size"]]) if lab and data["train_size"] >= 96 else None,
            "model_calls": 0,
            "automatic_deployment": False,
            "execution_enabled": False,
        }
        if strict_evidence:
            report["schema"] = "evoquant.shadow-cycle-strict/1"
            report["strict_evidence_blocked"] = strict_blocked
        report["receipt_id"] = digest(encoded(report))
        return report


def dispatch(action, data, *, workspace=None, db=None, budget=3, resume=False, strict_evidence=False):
    """Desktop uses a workspace, CLI single actions can supply explicit paths."""
    if type(strict_evidence) is not bool or (
        strict_evidence and action not in (CYCLE, "financial-shadow-register", "financial-shadow-review")
    ):
        raise ValueError("strict evidence mode requires register, review or cycle")
    if action not in ACTIONS or (resume and action != "financial-shadow-monitor"):
        raise ValueError("unsupported financial research action")
    if action == CYCLE:
        if workspace is None:
            raise ValueError("workspace required")
        return _cycle(data, workspace, budget, strict_evidence=strict_evidence)
    if action == "financial-shadow-lab":
        from .shadow_lab import explore

        return explore(data, budget)
    if action == "financial-shadow-arena":
        if workspace is None:
            from .shadow_arena import arena

            return arena(data)
        action = "financial-shadow-register"
    if action in STATEFUL:
        if workspace is not None:
            name = "monitor" if action == "financial-shadow-monitor" else "arena"
            db = _storage(workspace) / f"shadow-{name}.sqlite"
        if db is None:
            raise ValueError("ledger required")
        if action == "financial-shadow-monitor":
            from .shadow_ledger import track

            return track(data, db, resume=resume)
        from .shadow_registry import register, review

        return (register if action == "financial-shadow-register" else review)(
            data, db, strict_evidence=strict_evidence
        )
    from .financial_cognition import research, stress_scenarios

    return (research if action == "financial-cognition" else stress_scenarios)(data)
