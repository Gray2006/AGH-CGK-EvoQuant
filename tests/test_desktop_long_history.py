"""Long offline paper replay and an actual crash before SQLite transaction commit."""

import csv
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from evoquant.engine import Config, Strategy
from evoquant.history import HISTORY_FIELDS, CSVSource, import_history
from evoquant.history_paper import run_history
from evoquant.market import FIELDS, mechanism_fixtures
from evoquant.studio2 import Studio2

ROOT = Path(__file__).resolve().parents[1]


def long_snapshot(root, market, n=520):
    root.mkdir()
    profile, _ = mechanism_fixtures(2)[market]
    profile = replace(profile, effective_to="2025-12-31")
    source = root / "synthetic.csv"
    cal = root / "calendar.csv"
    day = date(2020, 1, 2)
    price = Decimal("100.00")
    with source.open("w", newline="", encoding="utf-8") as f, cal.open("w", newline="", encoding="utf-8") as g:
        writer = csv.DictWriter(f, fieldnames=HISTORY_FIELDS)
        calendar = csv.writer(g)
        writer.writeheader()
        calendar.writerow(FIELDS[:6])
        for i in range(n):
            while day.weekday() > 4:
                day += timedelta(days=1)
            open_at = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=1)
            close_at = open_at + timedelta(hours=6)
            first = price
            price = first + Decimal((3, -4, 2, -2)[(i // 30) % 4] + i % 5 - 2) / 10
            row = {
                "market": market, "instrument": profile.instrument, "currency": profile.currency,
                "date": day.isoformat(), "open_at": open_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "close_at": close_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "available_at": (close_at + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "open": first, "high": max(first, price), "low": min(first, price), "close": price,
                "volume": 100000, "tradable": 1, "buy_allowed": int(i % 43 != 1), "sell_allowed": int(i % 47 != 1),
                "band_state": "bounded" if market == "CN_A" else "unbounded",
                "lower_price": first - 5 if market == "CN_A" else "",
                "upper_price": first + 5 if market == "CN_A" else "",
            }
            writer.writerow(row)
            calendar.writerow([row[k] for k in FIELDS[:6]])
            day += timedelta(days=1)
    folder = import_history(CSVSource("artificial-long-history", source), profile, "2024-01-01T00:00:00Z", root / "cache")
    config = replace(Config(), initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
    return folder, cal, config


@pytest.mark.parametrize("market", ["CN_A", "US_EQUITY", "HK_EQUITY"])
def test_long_multi_market_reconciliation(market, tmp_path):
    folder, calendar, config = long_snapshot(tmp_path / "source", market)
    args = {"calendar": calendar, "config": config, "strategy": Strategy("trend", 5)}
    primary = tmp_path / "primary.sqlite"
    alternate = tmp_path / "alternate.sqlite"
    a = run_history(folder, primary, create_only=True, max_sessions=127, **args)
    assert a["completed_sessions"] == 127 and a["final_metrics"] is None
    with pytest.raises(ValueError, match="already exists"):
        run_history(folder, primary, create_only=True, max_sessions=256, **args)
    assert run_history(folder, primary, max_sessions=0, **args)["ledger"] == a["ledger"]
    for size in (256, 137):
        a = run_history(folder, primary, max_sessions=size, **args)
    b = run_history(folder, alternate, create_only=True, max_sessions=256, **args)
    for size in (256, 8):
        b = run_history(folder, alternate, max_sessions=size, **args)
    assert a["completed_sessions"] == b["completed_sessions"] == 520
    assert a["ledger"] == b["ledger"] and a["final_metrics"] == b["final_metrics"]
    assert a["fills"] > 0 and a["reconciled_sessions"] == 520 and a["model_tokens"] == 0
    retry = run_history(folder, primary, max_sessions=256, **args)
    assert retry["new_sessions"] == 0 and retry["ledger"] == a["ledger"]


def test_crash_before_commit_and_recover_exact_prefix(tmp_path):
    folder, calendar, config = long_snapshot(tmp_path / "source", "US_EQUITY", n=120)
    db = tmp_path / "crash.sqlite"
    args = {"calendar": calendar, "config": config, "strategy": Strategy("trend", 5)}
    first = run_history(folder, db, create_only=True, max_sessions=19, **args)
    script = (
        "import os,sys; from evoquant.paper import PaperJournal; from evoquant.cli import main;"
        "original=PaperJournal._append;"
        "PaperJournal._append=staticmethod(lambda *a:(original(*a),os._exit(23))[0]);"
        "sys.exit(main(sys.argv[1:]))"
    )
    command = [
        sys.executable, "-c", script, "paper-history", "--folder", str(folder), "--calendar", str(calendar),
        "--db", str(db), "--initial-cash", "1000000", "--strategy", "trend", "--lookback", "5",
        "--max-sessions", "47",
    ]
    process = subprocess.run(command, env=dict(os.environ, PYTHONPATH=str(ROOT / "src")), timeout=30, check=False)
    assert process.returncode == 23
    verified = run_history(folder, db, max_sessions=0, **args)
    assert verified["completed_sessions"] == 19 and verified["ledger"] == first["ledger"]
    resumed = run_history(folder, db, max_sessions=256, **args)
    reference = run_history(folder, tmp_path / "reference.sqlite", create_only=True, max_sessions=256, **args)
    assert resumed["completed_sessions"] == 120 and resumed["ledger"] == reference["ledger"]


def test_desktop_create_only_prevents_accidental_advance_and_gui_limit(tmp_path):
    folder, cal, _ = long_snapshot(tmp_path / "source", "US_EQUITY", n=60)
    b = Studio2(tmp_path / "work")
    folder_token = b._tools._register_selection("history-create", "folder", folder)["token"]
    calendar_token = b._tools._register_selection("history-create", "calendar", cal)["token"]
    values = {"folder": folder_token, "calendar": calendar_token, "sessions": "5", "lookback": "5", "cash": "1000000"}
    first = b.run_action("history-create", values)
    assert first["ok"] and first["result"]["data"]["completed_sessions"] == 5
    assert not b.run_action("history-create", values)["ok"]
    assert b.tool_catalog()["actions"]["history-create"]["fields"][-1]["maximum"] == 256
    assert not b.run_action("history-create", values | {"sessions": "257"})["ok"]
    verify = {
        "folder": b._tools._register_selection("history-verify", "folder", folder)["token"],
        "calendar": b._tools._register_selection("history-verify", "calendar", cal)["token"],
        "lookback": "5", "cash": "1000000",
    }
    result = b.run_action("history-verify", verify)
    assert result["ok"] and result["result"]["data"]["completed_sessions"] == 5


def test_strict_create_race_cannot_advance_existing_alias(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from evoquant import history_paper

    folder, cal, config = long_snapshot(tmp_path / "source", "US_EQUITY", n=30)
    db = tmp_path / "shared.sqlite"
    args = {"calendar": cal, "config": config, "strategy": Strategy("trend", 5)}
    original = history_paper.prepare_history
    gate = Barrier(2)

    def synchronized(*a, **k):
        plan = original(*a, **k)
        gate.wait(10)
        return plan

    monkeypatch.setattr(history_paper, "prepare_history", synchronized)

    def create(_):
        try:
            return run_history(folder, db, create_only=True, max_sessions=5, **args)
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, range(2)))
    assert sum(r is not None for r in results) == 1
    monkeypatch.setattr(history_paper, "prepare_history", original)
    assert run_history(folder, db, max_sessions=0, **args)["completed_sessions"] == 5
    # The explicitly documented old CLI semantics are unchanged.
    legacy = run_history(folder, db, create=True, max_sessions=3, **args)
    assert legacy["completed_sessions"] == 8
