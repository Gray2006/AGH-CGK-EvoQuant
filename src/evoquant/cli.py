"""Offline-only research interface."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .data import load, synthetic
from .engine import Config
from .report import replay, write_run


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evoquant")
    actions = p.add_subparsers(dest="action", required=True)
    for name in ("demo", "backtest"):
        sub = actions.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        sub.add_argument("--lookback", type=int, default=20)
        sub.add_argument("--initial-cash", default="10000")
        sub.add_argument("--fee-fixed", default="1")
        sub.add_argument("--fee-bps", default="5")
        sub.add_argument("--slippage-bps", default="10")
        sub.add_argument("--max-allocation", default="0.90")
        sub.add_argument("--max-drawdown", default="0.20")
        sub.add_argument("--max-volume-fraction", default="0.01")
        if name == "demo":
            sub.add_argument("--offline", action="store_true", help="demo never accesses a network")
        else:
            sub.add_argument("--csv", type=Path, required=True)
    actions.add_parser("replay").add_argument("manifest", type=Path)
    study = actions.add_parser("research", help="opt-in CGK experiment, offline only")
    study.add_argument("--db", type=Path, required=True)
    study.add_argument("--csv", type=Path)
    study.add_argument("--budget", type=int, default=4)
    check = actions.add_parser("validate", help="frozen CGK window review and degradation checks")
    check.add_argument("--db", type=Path, required=True)
    check.add_argument("--demo-fixture", action="store_true")
    check.add_argument("--study-csv", type=Path)
    check.add_argument("--review-csv", type=Path)
    check.add_argument("--monitor-csv", type=Path)
    check.add_argument("--window-size", type=int, default=60)
    check.add_argument("--budget-windows", type=int, default=24)
    check.add_argument("--audit-existing", action="store_true", help="recompute cached window metrics")
    rolling = actions.add_parser("walkforward", help="chronological rolling research and doubled cost stress")
    rolling.add_argument("--csv", type=Path)
    rolling.add_argument("--out", type=Path, required=True)
    rolling.add_argument("--min-train", type=int, default=100)
    rolling.add_argument("--test-size", type=int, default=60)
    rolling.add_argument("--gap", type=int, default=1)
    rollcheck = actions.add_parser("verify-walkforward", help="recompute an existing frozen rolling report")
    rollcheck.add_argument("report", type=Path)
    rollcheck.add_argument("--csv", type=Path)
    try:
        args = p.parse_args(argv)
        if args.action == "replay":
            result = replay(args.manifest)
        elif args.action in {"walkforward", "verify-walkforward"}:
            from .report import encoded
            from .walkforward import verify_walkforward, walkforward

            snapshot = load(args.csv) if args.csv else synthetic()
            if args.action == "walkforward":
                report = walkforward(
                    snapshot,
                    min_train=args.min_train,
                    test_size=args.test_size,
                    gap=args.gap,
                    source="user_csv" if args.csv else "synthetic",
                )
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("xb") as f:
                    f.write(encoded(report))
                result = {"status": "SIMULATED", "folds": len(report["folds"]), "report": str(args.out)}
            else:
                if (
                    args.report.is_symlink()
                    or not args.report.is_file()
                    or args.report.stat().st_size > 32 * 1024 * 1024
                ):
                    raise ValueError("rolling report must be a regular file of at most 32 MiB")
                report = json.loads(args.report.read_bytes())
                if not isinstance(report, dict) or not verify_walkforward(snapshot, report):
                    raise ValueError("rolling report recomputation differs")
                result = {"status": "VERIFIED", "folds": len(report["folds"])}
        elif args.action == "research":
            from .research import research

            if args.csv and args.csv.resolve() == args.db.resolve():
                raise ValueError("research database must not overwrite input CSV")
            result = research(load(args.csv) if args.csv else synthetic(), args.db, budget=args.budget)
        elif args.action == "validate":
            from .validation import mechanism_data, validate

            paths = [args.study_csv, args.review_csv, args.monitor_csv]
            if args.demo_fixture:
                if any(paths):
                    raise ValueError("demo fixture cannot be mixed with CSV inputs")
                train, review, monitor = synthetic(), *mechanism_data()
                source = "synthetic_mechanism"
            else:
                if not all(paths):
                    raise ValueError("provide study, review and monitoring CSVs or --demo-fixture")
                if any(path.resolve() == args.db.resolve() for path in paths):
                    raise ValueError("database must not overwrite CSV")
                train, review, monitor = (load(path) for path in paths)
                source = "user_csv"
            result = validate(
                train,
                review,
                monitor,
                args.db,
                window_size=args.window_size,
                budget_windows=args.budget_windows,
                source=source,
                audit_existing=args.audit_existing,
            )
        else:
            config = Config(**{name: getattr(args, name) for name in Config.__dataclass_fields__})
            snapshot = synthetic() if args.action == "demo" else load(args.csv)
            manifest = write_run(
                args.out, snapshot, config, args.lookback, "synthetic" if args.action == "demo" else "user_csv"
            )
            result = {
                "status": "SIMULATED",
                "report": str(args.out / "report.html"),
                "input_sha256": manifest["data_sha256"],
            }
    except (ValueError, OSError, TypeError, KeyError, sqlite3.Error) as exc:
        print(f"evoquant: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0
