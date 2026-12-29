from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from evoquant import data_quality as dq
from evoquant.engine import Config
from evoquant.history import HISTORY_FIELDS, CSVSource, import_history, verify_calendar, verify_history
from evoquant.market import FIELDS, MarketProfile
from evoquant.report import digest, encoded

ROOT = Path(__file__).resolve().parents[1]
FIRST = date(2024, 1, 2)
DAYS = [str(FIRST + timedelta(days=i)) for i in range(6)]
AS_OF = "2024-01-09T23:00:00Z"


def csv_bytes(fields, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(fields)
    writer.writerows(rows)
    return stream.getvalue().encode()


def profile(index, **changes):
    p = MarketProfile(
        market="US_EQUITY",
        instrument=f"ART-{index}",
        currency="USD",
        profile_id=f"synthetic-{index}",
        source_kind="synthetic",
        data_source="artificial fixture",
        rule_source="declared simulation only",
        effective_from="2024-01-01",
        effective_to="2024-01-31",
        quantity_step="1",
        price_tick="0.01",
        min_order_value="0.01",
        fixed_fee="1",
        buy_fee_bps="5",
        sell_fee_bps="5",
        cash_release_sessions=0,
        annual_sessions=252,
    )
    return replace(p, **changes)


def create_asset(
    root,
    index,
    *,
    p=None,
    days=None,
    calendar_days=None,
    open_hour=14,
    close_hour=21,
    late=False,
    proportional=False,
    limits=False,
    fraction_volume=False,
    source="synthetic shared revision v1",
):
    p = p or profile(index)
    days = DAYS if days is None else days
    calendar_days = DAYS if calendar_days is None else calendar_days

    def times(day):
        return f"{day}T{open_hour:02}:00:00Z", f"{day}T{close_hour:02}:00:00Z"

    rows = []
    for day in days:
        i = DAYS.index(day)
        a, b = times(day)
        if late:
            available = f"{date.fromisoformat(day) + timedelta(days=1)}T12:00:00Z"
        else:
            available = f"{day}T{close_hour:02}:30:00Z"
        if proportional:
            opening, closing = 200 + i * 2, 202 + i * 2
        elif index == 0:
            opening, closing = 100 + i, 101 + i
        else:
            opening, closing = 80 + i * i, 81 + i * i
        volume = "1000.5" if fraction_volume else "1000"
        rows.append(
            [
                p.market,
                p.instrument,
                p.currency,
                day,
                a,
                b,
                str(opening),
                str(closing),
                volume,
                "1",
                "0" if limits else "1",
                "1",
                "unbounded",
                "",
                "",
                str(closing),
                str(opening),
                available,
            ]
        )
    raw = root / f"raw-{index}.csv"
    raw.write_bytes(csv_bytes(HISTORY_FIELDS, rows))
    folder = import_history(CSVSource(source, raw), p, AS_OF, root / "cache")
    calendar = root / f"calendar-{index}.csv"
    calendar.write_bytes(
        csv_bytes(FIELDS[:6], [[p.market, p.instrument, p.currency, day, *times(day)] for day in calendar_days])
    )
    return {
        "symbol": f"X{index}",
        "folder": folder.relative_to(root).as_posix(),
        "history_manifest_sha256": digest((folder / "manifest.json").read_bytes()),
        "profile_file_sha256": digest((folder / "profile.json").read_bytes()),
        "calendar": calendar.name,
        "calendar_sha256": digest(calendar.read_bytes()),
    }


def manifest(root, assets, **changes):
    result = {
        "schema": dq.INPUT_SCHEMA,
        "currency": "USD",
        "first_session": DAYS[0],
        "last_session": DAYS[-1],
        "as_of": AS_OF,
        "config": asdict(Config()),
        "assets": assets,
    }
    result.update(changes)
    path = root / "audit-input.json"
    path.write_bytes(encoded(result))
    return path


def fixture(root):
    root.mkdir()
    return manifest(root, [create_asset(root, 0), create_asset(root, 1)])


def issue_codes(issues):
    return {i["code"] for i in issues}


def test_local_compatible_history_revalidated_read_only_and_cli(tmp_path, monkeypatch):
    root = tmp_path / "input"
    m = fixture(root)
    for entry in json.loads(m.read_bytes())["assets"]:
        folder = root / entry["folder"]
        assert verify_history(folder)["sessions"] == len(DAYS)
        verify_calendar(folder, root / entry["calendar"])

    def never(*args, **kwargs):
        raise AssertionError("no strategy calls allowed")

    monkeypatch.setattr("evoquant.engine.run", never)
    monkeypatch.setattr("evoquant.portfolio.portfolio_report", never)
    before = {p.relative_to(root): digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    r = dq.audit(m)
    assert r == dq.audit(m)
    assert r["local_integrity_and_alignment_pass"] and r["eligible_for_generic_portfolio"]
    assert r["status"] == "locally_compatible"
    assert r["shared_declared_source_symbol_groups"] == [["X0", "X1"]]
    assert not any(
        r[k]
        for k in (
            "external_source_verified",
            "external_vintage_verified",
            "actual_availability_verified",
            "external_calendar_verified",
            "independence_verified",
            "market_execution_certified",
        )
    )
    assert all(a["declared_availability_verified"] and a["calendar_matches"] for a in r["assets"])
    assert before == {p.relative_to(root): digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    output = tmp_path / "output.json"
    cmd = [sys.executable, "-m", "evoquant.data_quality", "--manifest", str(m)]
    opts = {"cwd": ROOT, "env": {**os.environ, "PYTHONPATH": str(ROOT / "src")}, "capture_output": True, "text": True}
    assert subprocess.run([*cmd, "--out", str(output)], check=False, **opts).returncode == 0
    assert output.read_bytes() == encoded(r)
    assert subprocess.run([*cmd, "--out", str(output)], check=False, **opts).returncode != 0
    assert subprocess.run([*cmd, "--verify", str(output)], check=False, **opts).returncode == 0
    output.write_bytes(b"{}")
    assert subprocess.run([*cmd, "--verify", str(output)], check=False, **opts).returncode != 0


@pytest.mark.parametrize("filename", ["manifest.json", "history.csv", "market.csv", "profile.json"])
def test_any_frozen_history_component_mutation_blocked(tmp_path, filename):
    m = fixture(tmp_path / "input")
    entry = json.loads(m.read_bytes())["assets"][0]
    target = m.parent / entry["folder"] / filename
    target.write_bytes(target.read_bytes() + b" ")
    r = dq.audit(m)
    assert not r["eligible_for_generic_portfolio"]
    assert not r["assets"][0]["history_integrity_verified"]
    assert "history_integrity_failed" in issue_codes(r["assets"][0]["issues"])


def test_missing_sessions_and_calendar_completeness(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    m = manifest(root, [create_asset(root, 0), create_asset(root, 1, days=[d for d in DAYS if d != DAYS[2]])])
    r = dq.audit(m)
    assert not r["eligible_for_generic_portfolio"]
    a = r["assets"][1]
    issue = next(i for i in a["issues"] if i["code"] == "calendar_missing_history")
    assert issue["details"] == {"count": 1, "first_20_dates": [DAYS[2]]}
    assert "dates_not_aligned" in issue_codes(r["cross_asset_issues"])


def test_duplicate_calendar_or_calendar_digest_mismatch(tmp_path):
    m = fixture(tmp_path / "input")
    obj = json.loads(m.read_bytes())
    entry = obj["assets"][0]
    cal = m.parent / entry["calendar"]
    raw = cal.read_bytes()
    cal.write_bytes(raw + raw.splitlines()[-1] + b"\n")
    r = dq.audit(m)
    assert "SHA-256" in str(r["assets"][0]["issues"])
    entry["calendar_sha256"] = digest(cal.read_bytes())
    m.write_bytes(encoded(obj))
    r = dq.audit(m)
    assert "duplicate calendar session" in str(r["assets"][0]["issues"])


def test_joint_availability_and_synchronized_utc_sessions(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    m = manifest(
        root,
        [
            create_asset(root, 0, open_hour=9, close_hour=10),
            create_asset(root, 1, open_hour=15, close_hour=16, late=True),
        ],
    )
    r = dq.audit(m)
    assert all(a["declared_availability_verified"] and a["calendar_matches"] for a in r["assets"])
    assert not r["local_integrity_and_alignment_pass"]
    assert {"utc_sessions_not_synchronized", "cross_asset_prior_bar_unavailable"} <= issue_codes(
        r["cross_asset_issues"]
    )


def test_as_of_and_exact_declared_range(tmp_path):
    m = fixture(tmp_path / "input")
    obj = json.loads(m.read_bytes())
    obj["as_of"] = "2024-01-08T23:00:00Z"
    obj["first_session"] = DAYS[1]
    m.write_bytes(encoded(obj))
    r = dq.audit(m)
    assert {"as_of_mismatch", "coverage_mismatch"} <= issue_codes(r["assets"][0]["issues"])
    assert not r["eligible_for_generic_portfolio"]


def test_duplicate_proportional_price_path_and_identity(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    first = create_asset(root, 0)
    second = create_asset(root, 1, p=profile(1, instrument="ART-0"), proportional=True)
    m = manifest(root, [first, second])
    r = dq.audit(m)
    assert {"duplicate_declared_instrument", "duplicate_economic_price_path"} <= issue_codes(r["cross_asset_issues"])
    assert not r["eligible_for_generic_portfolio"]
    assert r["assets"][0]["price_path_sha256"] == r["assets"][1]["price_path_sha256"]


def test_declared_rules_and_fee_mismatch_not_safe_generic_portfolio(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    m = manifest(
        root,
        [
            create_asset(root, 0),
            create_asset(
                root,
                1,
                p=profile(
                    1,
                    market="CN_A",
                    currency="CNY",
                    cash_release_sessions=1,
                    quantity_step="100",
                    min_order_value="1",
                    annual_sessions=365,
                    sell_fee_bps="7",
                ),
                limits=True,
                fraction_volume=True,
            ),
        ],
    )
    r = dq.audit(m)
    row = r["assets"][1]
    assert row["history_integrity_verified"] and row["calendar_matches"]
    assert "currency_mismatch" in issue_codes(row["issues"])
    assert not row["generic_compatibility"]["compatible"]
    blockers = issue_codes(row["generic_compatibility"]["blockers"])
    assert {
        "a_share_rules_unsupported",
        "integer_quantity_step",
        "minimum_order_value",
        "immediate_settlement",
        "side_fee_mismatch",
        "annual_session_assumption",
        "session_specific_rules",
        "noninteger_or_invalid_volume",
    } <= blockers
    assert not r["eligible_for_generic_portfolio"]


def test_only_rule_compatibility_can_fail_without_integrity_failure(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    m = manifest(root, [create_asset(root, 0), create_asset(root, 1, p=profile(1, cash_release_sessions=1))])
    r = dq.audit(m)
    assert r["local_integrity_and_alignment_pass"]
    assert not r["eligible_for_generic_portfolio"]
    assert "immediate_settlement" in issue_codes(r["assets"][1]["generic_compatibility"]["blockers"])


@pytest.mark.parametrize("change", ["absolute", "traversal", "bad_hash", "duplicate", "oversized"])
def test_manifest_paths_bounds_and_duplicate_validation(tmp_path, monkeypatch, change):
    m = fixture(tmp_path / "input")
    obj = json.loads(m.read_bytes())
    if change == "absolute":
        obj["assets"][0]["folder"] = str(m.parent / obj["assets"][0]["folder"])
    elif change == "traversal":
        obj["assets"][0]["calendar"] = "../not-authorized.csv"
    elif change == "bad_hash":
        obj["assets"][0]["calendar_sha256"] = "not-a-hash"
    elif change == "duplicate":
        obj["assets"][1]["symbol"] = obj["assets"][0]["symbol"]
    elif change == "oversized":
        monkeypatch.setattr(dq, "TOTAL_LIMIT", 100)
    m.write_bytes(encoded(obj))
    if change in {"bad_hash", "duplicate"}:
        with pytest.raises(ValueError):
            dq.audit(m)
    else:
        r = dq.audit(m)
        assert not r["eligible_for_generic_portfolio"]


def test_symlink_input_rejected(tmp_path):
    m = fixture(tmp_path / "input")
    obj = json.loads(m.read_bytes())
    calendar = m.parent / obj["assets"][0]["calendar"]
    link = m.parent / "linked.csv"
    try:
        link.symlink_to(calendar)
    except OSError:
        pytest.skip("symlink permission unavailable")
    obj["assets"][0]["calendar"] = link.name
    m.write_bytes(encoded(obj))
    r = dq.audit(m)
    assert "symlink" in str(r["assets"][0]["issues"])
    assert not r["eligible_for_generic_portfolio"]


def test_compatible_declared_fixture_can_prepare_generic_integer_portfolio(tmp_path):
    from evoquant.data import FIELDS as GENERIC_FIELDS
    from evoquant.market import load_market, load_profile
    from evoquant.portfolio import SCHEMA, load_portfolio
    from evoquant.strategy_dsl import SCHEMA as DSL_SCHEMA

    m = fixture(tmp_path / "input")
    result = dq.audit(m)
    assert result["eligible_for_generic_portfolio"]
    plan = json.loads(m.read_bytes())
    assets = []
    for entry in plan["assets"]:
        folder = m.parent / entry["folder"]
        data = load_market(folder / "market.csv", load_profile(folder / "profile.json"))
        raw = csv_bytes(
            GENERIC_FIELDS,
            [[str(b.day), str(b.open), str(b.close), b.volume, int(b.tradable)] for b in data.snapshot.bars],
        )
        name = f"generic-{entry['symbol']}.csv"
        (m.parent / name).write_bytes(raw)
        assets.append(
            {
                "symbol": entry["symbol"],
                "csv": name,
                "sha256": digest(raw),
                "weight": "0.4",
                "strategies": [
                    {"weight": "1", "spec": {"schema": DSL_SCHEMA, "expression": "close > 0", "parameters": {}}}
                ],
            }
        )
    generic = m.parent / "generic-manifest.json"
    generic.write_bytes(
        encoded(
            {
                "schema": SCHEMA,
                "currency": plan["currency"],
                "config": plan["config"],
                "allocation_mode": "fixed",
                "max_asset_weight": "0.45",
                "rebalance_every": 1,
                "risk_lookback": 5,
                "assets": assets,
            }
        )
    )
    _, loaded, _, _ = load_portfolio(generic)
    assert len(loaded) == 2  # Pure structural preflight; no investment or orders.


def test_blocked_audit_report_remains_reproducible_not_successful_eligibility(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    m = manifest(root, [create_asset(root, 0), create_asset(root, 1, p=profile(1, market="CN_A"))])
    report = tmp_path / "blocked.json"
    created = dq.run(m, report)
    assert created["status"] == "blocked" and not created["eligible_for_generic_portfolio"]
    verified = dq.run(m, report, verify=True)
    assert verified["verified"] and not verified["eligible_for_generic_portfolio"]
