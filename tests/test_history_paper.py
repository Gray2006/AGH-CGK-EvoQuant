import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.engine import Config, Strategy
from evoquant.history import HISTORY_FIELDS, CSVSource, import_history
from evoquant.history_paper import prepare_history, run_history
from evoquant.market import FIELDS, mechanism_fixtures
from evoquant.paper import PaperJournal, _digest

CUTOFF = "2024-01-01T00:00:00Z"


def snapshot(tmp_path, market="US_EQUITY", *, changed=False, declared=False, delayed=False):
    profile, raw = mechanism_fixtures(60)[market]
    if declared:
        profile = replace(profile, source_kind="user_declared")
    rows = list(csv.DictReader(io.StringIO(raw.decode())))
    source = tmp_path / ("changed.csv" if changed else "source.csv")
    calendar = tmp_path / "calendar.csv"
    with (
        source.open("w", newline="", encoding="utf-8") as file,
        calendar.open("w", newline="", encoding="utf-8") as cal,
    ):
        writer = csv.DictWriter(file, fieldnames=HISTORY_FIELDS)
        writer.writeheader()
        calendar_writer = csv.writer(cal)
        calendar_writer.writerow(FIELDS[:6])
        for i, row in enumerate(rows):
            if changed and i >= 40:
                row["close"] = str(Decimal(row["close"]) * 2)
            prices = [Decimal(row[k]) for k in ("open", "close")]
            row.update(high=max(prices), low=min(prices), available_at=row["close_at"])
            if delayed and i == 40:
                later = datetime.fromisoformat(row["close_at"]) + timedelta(minutes=7)
                row["available_at"] = later.strftime("%Y-%m-%dT%H:%M:%SZ")
            writer.writerow(row)
            calendar_writer.writerow([row[k] for k in FIELDS[:6]])
    folder = import_history(CSVSource("synthetic-history-fixture", source), profile, CUTOFF, tmp_path / "cache")
    return folder, calendar, replace(Config(), initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")


@pytest.mark.parametrize("market", ["CN_A", "US_EQUITY", "HK_EQUITY"])
def test_causal_market_reconciliation_resume_and_exact_replay(tmp_path, market):
    folder, calendar, config = snapshot(tmp_path, market)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    kwargs = {"calendar": calendar, "config": config, "strategy": Strategy("trend", 5)}
    plan = prepare_history(folder, **kwargs)
    assert len(plan.groups) == 60 and sum(d["fills"] for d in plan.days) > 0
    assert all(d["signal_available_at"] < d["opening_at"] for d in plan.days if d["orders"])
    db = tmp_path / "resumed.sqlite"
    first = run_history(folder, db, create=True, max_sessions=11, **kwargs)
    assert first["completed_sessions"] == 11 and first["final_metrics"] is None
    assert run_history(folder, db, max_sessions=0, **kwargs)["ledger"] == first["ledger"]
    resumed = run_history(folder, db, max_sessions=256, **kwargs)
    uninterrupted = run_history(folder, tmp_path / "one.sqlite", create=True, max_sessions=256, **kwargs)
    assert resumed["status"] == "COMPLETE_RECONCILED_SIMULATION"
    assert resumed["ledger"] == uninterrupted["ledger"]
    assert resumed["final_metrics"] == uninterrupted["final_metrics"]
    assert resumed["fills"] == len(plan.market_run["result"]["fills"])
    assert resumed["reconciled_sessions"] == 60 and resumed["model_tokens"] == 0
    retry = run_history(folder, db, max_sessions=256, **kwargs)
    assert retry["new_sessions"] == 0 and retry["ledger"] == resumed["ledger"]
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_future_change_cannot_change_earlier_orders_or_states(tmp_path):
    old_folder, calendar, config = snapshot(tmp_path)
    old = prepare_history(old_folder, calendar=calendar, config=config, strategy=Strategy("trend", 5))
    new_folder, calendar, _ = snapshot(tmp_path, changed=True)
    new = prepare_history(new_folder, calendar=calendar, config=config, strategy=Strategy("trend", 5))
    assert old.binding != new.binding
    assert old.groups[:40] == new.groups[:40]
    assert old.state_hashes[:40] == new.state_hashes[:40]
    assert old.days[:40] == new.days[:40]
    assert old.market_run["result"]["curve"][:40] == new.market_run["result"]["curve"][:40]


def test_frozen_plan_rejects_mutated_input_incompatible_strategy_and_manual_events(tmp_path):
    folder, cal, config = snapshot(tmp_path)
    db = tmp_path / "bound.sqlite"
    original = run_history(folder, db, calendar=cal, config=config, create=True, max_sessions=5)
    with pytest.raises(ValueError, match="binding differs"):
        run_history(folder, db, calendar=cal, config=config, strategy=Strategy("hold"), max_sessions=1)
    with pytest.raises(ValueError, match="frozen session plan"):
        PaperJournal(db).apply({"id": "bad", "action": "advance"})
    changed, cal, _ = snapshot(tmp_path, changed=True)
    with pytest.raises(ValueError, match="binding differs"):
        run_history(changed, db, calendar=cal, config=config)
    (folder / "market.csv").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="projection"):
        run_history(folder, db, calendar=cal, config=config)
    assert PaperJournal(db).status() == original["ledger"]


def test_declared_requires_separate_matching_calendar_and_no_overwrite(tmp_path):
    folder, cal, config = snapshot(tmp_path, declared=True)
    db = tmp_path / "bound.sqlite"
    with pytest.raises(ValueError, match="separately supplied"):
        run_history(folder, db, config=config, create=True)
    assert not db.exists()
    before = cal.read_bytes()
    cal.write_bytes(before.replace(b"US_EQUITY", b"HK_EQUITY", 1))
    with pytest.raises(ValueError, match="calendar mismatch"):
        run_history(folder, db, calendar=cal, config=config, create=True)
    assert not db.exists()
    cal.write_bytes(before)
    with pytest.raises(ValueError, match="must not write"):
        run_history(folder, folder / "journal.sqlite", calendar=cal, config=config, create=True)
    with pytest.raises(ValueError, match="must not write"):
        run_history(folder, cal, calendar=cal, config=config, create=True)
    assert cal.read_bytes() == before and not (folder / "journal.sqlite").exists()


def test_fractional_price_per_lot_rejected_before_creation(tmp_path):
    folder, cal, cfg = snapshot(tmp_path, "CRYPTO_SPOT")
    db = tmp_path / "unsupported.sqlite"
    with pytest.raises(ValueError, match="minor.unit"):
        run_history(folder, db, calendar=cal, config=cfg, create=True)
    assert not db.exists()


def test_resume_concurrency_has_no_double_fills(tmp_path):
    folder, cal, cfg = snapshot(tmp_path)
    db = tmp_path / "shared.sqlite"
    args = {"calendar": cal, "config": cfg, "strategy": Strategy("trend", 5)}
    first = run_history(folder, db, create=True, max_sessions=1, **args)

    def advance(_):
        return run_history(folder, db, max_sessions=5, **args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(advance, range(2)))
    assert sum(x["new_sessions"] for x in results) == 10
    check = run_history(folder, db, max_sessions=0, **args)
    assert check["completed_sessions"] == 11
    one = run_history(folder, tmp_path / "independent.sqlite", create=True, max_sessions=11, **args)
    assert one["ledger"] == check["ledger"]
    assert first["ledger"]["event_count"] < check["ledger"]["event_count"]


def test_unavailable_previous_bar_never_cached(tmp_path):
    folder, _, _ = snapshot(tmp_path)
    path = tmp_path / "bad.csv"
    rows = list(csv.DictReader(io.StringIO((folder / "history.csv").read_text())))
    rows[0]["available_at"] = rows[1]["open_at"]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=HISTORY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    profile, _ = mechanism_fixtures(60)["US_EQUITY"]
    with pytest.raises(ValueError, match="previous bar unavailable"):
        import_history(CSVSource("bad-history", path), profile, CUTOFF, tmp_path / "bad-cache")
    assert not (tmp_path / "bad-cache").exists()


def test_cli_history_progress_and_read_only_verification(tmp_path, capsys):
    folder, cal, _ = snapshot(tmp_path)
    db = tmp_path / "cli.sqlite"
    args = [
        "paper-history",
        "--folder",
        str(folder),
        "--calendar",
        str(cal),
        "--db",
        str(db),
        "--strategy",
        "trend",
        "--lookback",
        "5",
        "--initial-cash",
        "1000000",
    ]
    assert main(args + ["--create", "--max-sessions", "6"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["completed_sessions"] == 6 and first["final_metrics"] is None
    assert main(args + ["--max-sessions", "0"]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["new_sessions"] == 0 and verified["ledger"] == first["ledger"]
    assert main(args + ["--max-sessions", "256"]) == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["completed_sessions"] == 60


def test_reconciliation_failure_rolls_back_complete_batch(tmp_path):
    folder, cal, config = snapshot(tmp_path)
    plan = prepare_history(folder, calendar=cal, config=config, strategy=Strategy("trend", 5))
    wrong = list(plan.state_hashes)
    wrong[7] = "0" * 64
    journal = PaperJournal.create(
        tmp_path / "bound.sqlite", currency="USD", cash=100_000_000, kind="history", binding=plan.binding
    )
    initial = journal.status()
    with pytest.raises(ValueError, match="plan digest"):
        journal.advance_history(plan.identity, plan.groups, wrong, 8)
    assert journal.status() == initial
    assert journal.advance_history(plan.identity, plan.groups, plan.state_hashes, 8)["completed_sessions"] == 8

    # An internally consistent but wrong independent reconciliation must also fail atomically,
    # even when the account header binds that erroneous plan.
    invalid_identity = {**plan.identity, "state_hashes_sha256": _digest(wrong)}
    bad = PaperJournal.create(
        tmp_path / "wrong.sqlite",
        currency="USD",
        cash=100_000_000,
        kind="history",
        binding=_digest(invalid_identity),
    )
    before = bad.status()
    with pytest.raises(ValueError, match="state differs"):
        bad.advance_history(invalid_identity, plan.groups, wrong, 8)
    assert bad.status() == before


def test_signal_receipt_uses_declared_delayed_availability(tmp_path):
    from datetime import UTC, datetime, timedelta

    folder, cal, config = snapshot(tmp_path)
    path = tmp_path / "delayed.csv"
    rows = list(csv.DictReader(io.StringIO((folder / "history.csv").read_text())))
    for row in rows:
        at = datetime.fromisoformat(row["close_at"]) + timedelta(minutes=45)
        row["available_at"] = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=HISTORY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    profile, _ = mechanism_fixtures(60)["US_EQUITY"]
    delayed = import_history(CSVSource("delayed-fixture", path), profile, CUTOFF, tmp_path / "cache")
    plan = prepare_history(delayed, calendar=cal, config=config, strategy=Strategy("trend", 5))
    for i, day in enumerate(plan.days):
        if day["orders"]:
            assert day["signal_available_at"] == rows[i - 1]["available_at"]
            assert day["signal_available_at"] != rows[i - 1]["close_at"]
            assert day["signal_available_at"] < day["opening_at"]


def test_quality_only_observes_completed_sessions(tmp_path):
    from evoquant.studio2_tools import visible_result

    folder, calendar, config = snapshot(tmp_path, changed=True, delayed=True)
    db = tmp_path / "progress.sqlite"
    args = {"calendar": calendar, "config": config}
    partial = run_history(folder, db, create=True, max_sessions=40, **args)
    assert partial["observed_quality"]["max_declared_lag_seconds"] == 0
    assert not partial["observed_quality"]["issues"]
    assert partial["observed_quality"]["through"] == partial["last_session"]["date"]
    later = run_history(folder, db, max_sessions=20, **args)
    assert later["observed_quality"]["issues"]
    assert later["observed_quality"]["max_declared_lag_seconds"] == 420
    assert "价格跳变" in visible_result(later)["rows"][0]["行情提示"]
    assert run_history(folder, db, max_sessions=0, **args)["observed_quality"] == later["observed_quality"]
