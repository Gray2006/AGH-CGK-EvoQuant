import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from evoquant import minute_feed_audit as feed
from evoquant.report import digest, encoded
from evoquant.session_clock import SCHEMA as CAL_SCHEMA


def stamp(hour, minute, second=0, day=4):
    return f"2027-01-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z"


def calendar(market="CN_A", intervals=None, known=None):
    return encoded(
        {
            "schema": CAL_SCHEMA,
            "market": market,
            "source": "fictional complete calendar fixture",
            "known_at": known or stamp(0, 0, day=3),
            "first_day": "2027-01-03",
            "last_day": "2027-01-05",
            "sessions": [
                {"date": "2027-01-03", "intervals": []},
                {
                    "date": "2027-01-04",
                    "intervals": intervals
                    if intervals is not None
                    else [[stamp(1, 30), stamp(1, 32)], [stamp(5, 0), stamp(5, 2)]],
                },
                {"date": "2027-01-05", "intervals": []},
            ],
        }
    )


def row(symbol, minute, **changes):
    return {
        "symbol": symbol,
        "minute_start": minute,
        "open": "10",
        "high": "10.20",
        "low": "9.90",
        "close": "10.10",
        "volume": "100",
        **changes,
    }


def batch(seq, received, rows, *, status="ok", requested=None):
    return {"seq": seq, "status": status, "requested_at": requested or received, "recorded_at": received, "rows": rows}


def raw(*batches):
    return b"".join(json.dumps(b, separators=(",", ":")).encode() + b"\n" for b in batches)


def config(data, cal, *, cutoff=None, start=None, **changes):
    return {
        "schema": feed.INPUT,
        "market": "CN_A",
        "source": "local:approved-file-fixture",
        "dataset_kind": "synthetic",
        "roster_source": "synthetic explicit symbol list",
        "roster_known_at": stamp(0, 0, day=3),
        "symbols": ["SH.600000", "SZ.000001"],
        "window_start": start or stamp(1, 30),
        "as_of": cutoff or stamp(5, 3),
        "max_delivery_lag_seconds": 30,
        "calendar_sha256": digest(cal),
        "batches_sha256": digest(data),
        **changes,
    }


def both(minute):
    return [row("SH.600000", minute), row("SZ.000001", minute)]


def complete():
    return raw(
        batch(1, stamp(1, 31, 5), both(stamp(1, 30))),
        batch(2, stamp(1, 32, 5), both(stamp(1, 31))),
        batch(3, stamp(5, 1, 5), both(stamp(5, 0))),
        batch(4, stamp(5, 2, 5), both(stamp(5, 1))),
    )


def evaluate(data, cal=None, **changes):
    cal = cal or calendar()
    return feed.audit(config(data, cal, **changes), cal, data)["audit"]


def test_complete_two_intervals_and_no_market_certification():
    a = evaluate(complete())
    assert a["status"] == "complete_declared_window" and a["declared_window_complete"]
    assert a["totals"] == {
        "expected_slots": 8,
        "usable_observed_slots": 8,
        "timely_slots": 8,
        "late_first_receipt_slots": 0,
        "disputed_slots": 0,
        "due_missing_slots": 0,
        "pending_missing_slots": 0,
        "mature_slots": 8,
        "timely_coverage": 1,
        "usable_coverage": 1,
    }
    assert a["calendar_state_at_cutoff"] == "after_close"
    assert not any(
        a[k]
        for k in (
            "provider_access_verified",
            "full_market_verified",
            "live_feed_verified",
            "research_or_trading_eligible",
        )
    )


def test_pending_vs_due_late_empty_no_zero_denominator():
    cal = calendar()
    first = raw(batch(1, stamp(1, 31, 5), [row("SH.600000", stamp(1, 30))]))
    pending = evaluate(first, cal, cutoff=stamp(1, 31, 10))
    assert pending["status"] == "awaiting_receipts"
    assert pending["totals"]["pending_missing_slots"] == 1 and pending["totals"]["due_missing_slots"] == 0
    due = evaluate(first, cal, cutoff=stamp(1, 31, 30))
    assert due["status"] == "incomplete_or_disputed" and due["totals"]["due_missing_slots"] == 1
    late = raw(batch(1, stamp(1, 31, 31), both(stamp(1, 30))))
    a = evaluate(late, cal, cutoff=stamp(1, 31, 40))
    assert a["totals"]["late_first_receipt_slots"] == 2 and a["batch_counts"]["late_rows"] == 2
    assert a["totals"]["timely_coverage"] == 0 and not a["declared_window_complete"]
    empty = evaluate(b"", cal, cutoff=stamp(5, 3))
    assert empty["totals"]["due_missing_slots"] == 8 and empty["status"] == "incomplete_or_disputed"
    closed = evaluate(b"", cal, start=stamp(1, 30, day=3), cutoff=stamp(2, 0, day=3))
    assert closed["status"] == "no_closed_minutes" and closed["totals"]["timely_coverage"] is None
    assert not closed["declared_window_complete"] and closed["calendar_state_at_cutoff"] == "closed_date"


def test_duplicates_conflicts_and_first_receipt_times():
    data = raw(
        batch(1, stamp(1, 31, 5), both(stamp(1, 30))),
        batch(
            2,
            stamp(1, 31, 40),
            [row("SH.600000", stamp(1, 30), close="10.100"), row("SZ.000001", stamp(1, 30), close="10.11")],
        ),
    )
    a = evaluate(data, cutoff=stamp(1, 31, 50))
    assert a["batch_counts"]["duplicate_rows"] == 1 and a["batch_counts"]["conflicting_rows"] == 1
    assert a["batch_counts"]["late_rows"] == 2
    assert a["totals"]["usable_observed_slots"] == 1 and a["totals"]["timely_slots"] == 1
    assert a["totals"]["disputed_slots"] == 1 and a["totals"]["late_first_receipt_slots"] == 0
    assert a["status"] == "incomplete_or_disputed"


def test_tolerate_exact_retry_only_without_inflating_coverage_and_zero_volume():
    first = row("SH.600000", stamp(1, 30), volume="0")
    second = row("SZ.000001", stamp(1, 30))
    a = evaluate(
        raw(batch(1, stamp(1, 31, 1), [first, second]), batch(2, stamp(1, 31, 45), [first])), cutoff=stamp(1, 31, 50)
    )
    assert a["status"] == "complete_declared_window"
    assert a["totals"]["timely_slots"] == 2 and a["batch_counts"]["duplicate_rows"] == 1
    assert a["batch_counts"]["zero_volume_rows"] == 2
    assert not a["research_or_trading_eligible"]


def test_missing_seq_failed_empty_undeclared_premature_lunch_rows():
    data = raw(
        batch(
            2,
            stamp(1, 31, 1),
            [row("SH.600000", stamp(1, 30)), row("SH.600000", stamp(1, 31)), row("unknown", stamp(1, 30))],
        ),
        batch(4, stamp(2, 0), [], status="failed"),
        batch(5, stamp(2, 1), []),
        batch(6, stamp(4, 0), [row("SZ.000001", stamp(3, 0))]),
    )
    a = evaluate(data)
    assert a["sequence_gap_examples"] == [[1, 1], [3, 3]]
    for key, n in {
        "sequence_missing": 2,
        "failed_batches": 1,
        "empty_success_batches": 1,
        "undeclared_symbol_rows": 1,
        "premature_rows": 1,
        "outside_scheduled_window_rows": 1,
    }.items():
        assert a["batch_counts"][key] == n and key in a["blockers"]
    assert a["totals"]["expected_slots"] == 8 and a["totals"]["usable_observed_slots"] == 1


@pytest.mark.parametrize(
    "data",
    [
        raw(batch(1, stamp(1, 31, 5), []), batch(1, stamp(1, 31, 6), [])),
        raw(batch(1, stamp(1, 31, 5), []), batch(2, stamp(1, 31, 4), [])),
        raw(batch(1, stamp(5, 4), [])),
        raw(batch(1, stamp(1, 31), [row("SH.600000", stamp(1, 30), high="9.00")])),
        raw(batch(1, stamp(1, 31), [row("SH.600000", stamp(1, 30), volume="NaN")])),
        raw(batch(1, stamp(1, 31), [row("SH.600000", stamp(1, 30, 2))])),
        raw(batch(1, stamp(1, 31), both(stamp(1, 30)), status="failed")),
        raw(batch(1, stamp(1, 31), []))[:-1],
        b'{"seq":1,"seq":2}\n',
    ],
)
def test_reject_invalid_contract(data):
    with pytest.raises(ValueError):
        evaluate(data)


def test_calendar_and_roster_known_by_start_and_full_coverage():
    with pytest.raises(ValueError, match="available"):
        evaluate(b"", calendar(known=stamp(1, 31)))
    with pytest.raises(ValueError, match="available"):
        evaluate(b"", roster_known_at=stamp(1, 31))
    with pytest.raises(ValueError, match="covered"):
        evaluate(b"", cutoff="2027-01-06T20:00:00Z")
    with pytest.raises(ValueError, match="minute-aligned"):
        evaluate(b"", calendar(intervals=[[stamp(1, 30, 5), stamp(1, 32)]]))
    with pytest.raises(ValueError, match="SHA"):
        evaluate(b"", calendar_sha256="0" * 64)


def test_us_dst_calendar_utc_intervals_not_china_defaults():
    cal = encoded(
        {
            "schema": CAL_SCHEMA,
            "market": "US_EQUITY",
            "source": "fixture",
            "known_at": "2027-03-13T00:00:00Z",
            "first_day": "2027-03-15",
            "last_day": "2027-03-15",
            "sessions": [{"date": "2027-03-15", "intervals": [["2027-03-15T13:30:00Z", "2027-03-15T13:31:00Z"]]}],
        }
    )
    data = raw(batch(1, "2027-03-15T13:31:15Z", [row("NYSE.A", "2027-03-15T13:30:00Z")]))
    a = evaluate(
        data, cal, market="US_EQUITY", symbols=["NYSE.A"], start="2027-03-15T13:30:00Z", cutoff="2027-03-15T13:32:00Z"
    )
    assert a["totals"]["expected_slots"] == 1 and a["declared_window_complete"]


def test_checkpoint_valid_append_and_recompute_against_original_as_of():
    cal = calendar()
    prefix = raw(batch(1, stamp(1, 31, 5), both(stamp(1, 30))))
    before = feed.audit(config(prefix, cal, cutoff=stamp(1, 31, 10)), cal, prefix)
    data = complete()
    # The bytes of the earlier batch are intentionally the exact prefix.
    assert data.startswith(prefix)
    newer = feed.audit(config(data, cal), cal, data, prior=before)
    assert newer["checkpoint"]["prefix_verified"] and newer["audit"]["declared_window_complete"]
    assert newer["checkpoint"]["prior_batch_prefix_bytes"] == len(prefix)
    assert newer["checkpoint"]["prior_audit_sha256"] == digest(encoded(before["audit"]))


def test_checkpoint_refuses_rewritten_truncated_backdated_and_tampered_prior():
    cal = calendar()
    prefix = raw(batch(1, stamp(1, 31, 5), both(stamp(1, 30))))
    before = feed.audit(config(prefix, cal, cutoff=stamp(1, 31, 15)), cal, prefix)
    rewrite = prefix.replace(b'"volume":"100"', b'"volume":"101"', 1)
    backdated = prefix + raw(batch(2, stamp(1, 31, 10), both(stamp(1, 30))))
    for data in (rewrite, b"", backdated):
        with pytest.raises(ValueError):
            feed.audit(config(data, cal), cal, data, prior=before)
    tampered = json.loads(encoded(before))
    tampered["audit"]["totals"]["timely_slots"] = 0
    with pytest.raises(ValueError, match="recompute"):
        feed.audit(config(complete(), cal), cal, complete(), prior=tampered)
    with pytest.raises(ValueError, match="fixed config"):
        feed.audit(config(complete(), cal, roster_source="changed"), cal, complete(), prior=before)
    with pytest.raises(ValueError, match="increasing cutoff"):
        feed.audit(config(prefix, cal, cutoff=stamp(1, 31, 15)), cal, prefix, prior=before)


def test_real_module_cli(tmp_path):
    import os
    import subprocess
    import sys

    cal, data = calendar(), complete()
    manifest, calfile, batchfile, report = (
        tmp_path / name for name in ("manifest.json", "calendar.json", "batches.jsonl", "report.json")
    )
    manifest.write_bytes(encoded(config(data, cal)))
    calfile.write_bytes(cal)
    batchfile.write_bytes(data)
    cmd = [
        sys.executable,
        "-m",
        "evoquant.minute_feed_audit",
        "--manifest",
        str(manifest),
        "--calendar",
        str(calfile),
        "--batches",
        str(batchfile),
    ]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    r = subprocess.run(cmd + ["--out", str(report)], check=False, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    original = report.read_bytes()
    r = subprocess.run(cmd + ["--verify", str(report)], check=False, capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "VERIFIED" in r.stdout
    r = subprocess.run(cmd + ["--out", str(report)], check=False, capture_output=True, text=True, env=env)
    assert r.returncode == 2 and report.read_bytes() == original
    report.write_bytes(original + b" ")
    assert subprocess.run(cmd + ["--verify", str(report)], check=False, capture_output=True, env=env).returncode == 2


def test_window_bounded_before_allocating_universe_slots():
    start = datetime.fromisoformat("2027-01-04T00:00:00+00:00")
    end = start + timedelta(days=1)
    fmt = lambda d: d.isoformat().replace("+00:00", "Z")
    cal = encoded(
        {
            "schema": CAL_SCHEMA,
            "market": "CRYPTO_SPOT",
            "source": "fixture",
            "known_at": stamp(0, 0, day=3),
            "first_day": "2027-01-04",
            "last_day": "2027-01-04",
            "sessions": [{"date": "2027-01-04", "intervals": [[fmt(start), fmt(end)]]}],
        }
    )
    with pytest.raises(ValueError, match="slot count"):
        evaluate(
            b"",
            cal,
            market="CRYPTO_SPOT",
            symbols=[f"s{i:04d}" for i in range(1000)],
            start=fmt(start),
            cutoff=fmt(end),
        )


def test_fresh_cross_section_never_proves_previous_minutes():
    from test_intraday_snapshot import evaluate as point_audit
    from test_intraday_snapshot import fixture as point_fixture

    snapshot_config, roster, quotes = point_fixture()
    snapshot = point_audit(snapshot_config, roster, quotes)
    assert snapshot["state"] == "live_display_snapshot" and snapshot["market"]["fresh"] == 1000
    # The existing module is correct for a single display time but cannot attest to the preceding 29 minutes.
    day = snapshot_config["session"]
    cal = encoded(
        {
            "schema": CAL_SCHEMA,
            "market": "CN_A",
            "source": "fictional continuity test",
            "known_at": day + "T00:00:00Z",
            "first_day": day,
            "last_day": day,
            "sessions": [{"date": day, "intervals": [[day + "T01:30:00Z", day + "T02:00:00Z"]]}],
        }
    )
    symbols = sorted(q[1] for q in quotes)
    data = raw(batch(1, day + "T02:00:00Z", [row(s, day + "T01:59:00Z") for s in symbols]))
    result = evaluate(
        data,
        cal,
        symbols=symbols,
        roster_known_at=day + "T00:00:00Z",
        start=day + "T01:30:00Z",
        cutoff=day + "T02:00:00Z",
    )
    assert result["totals"]["expected_slots"] == 30_000
    assert result["totals"]["timely_slots"] == 1000 and result["totals"]["due_missing_slots"] == 29_000
    assert result["status"] == "incomplete_or_disputed"


def test_resume_cli_prefix_and_backfill(tmp_path):
    import os
    import subprocess
    import sys

    cal = calendar()
    prefix = raw(batch(1, stamp(1, 31, 5), both(stamp(1, 30))))
    first_manifest, second_manifest, calfile, batchfile, report, later = (
        tmp_path / n
        for n in ("first.json", "second.json", "calendar.json", "capture.jsonl", "first-audit.json", "later-audit.json")
    )
    first_manifest.write_bytes(encoded(config(prefix, cal, cutoff=stamp(1, 31, 10))))
    calfile.write_bytes(cal)
    batchfile.write_bytes(prefix)
    cmd = [sys.executable, "-m", "evoquant.minute_feed_audit", "--calendar", str(calfile), "--batches", str(batchfile)]
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    first = subprocess.run(
        cmd + ["--manifest", str(first_manifest), "--out", str(report)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert first.returncode == 0, first.stderr
    original = report.read_bytes()
    batchfile.write_bytes(complete())
    second_manifest.write_bytes(encoded(config(complete(), cal)))
    args = cmd + ["--manifest", str(second_manifest), "--prior", str(report)]
    assert subprocess.run(args + ["--out", str(later)], check=False, capture_output=True, env=env).returncode == 0
    assert subprocess.run(args + ["--verify", str(later)], check=False, capture_output=True, env=env).returncode == 0
    assert json.loads(later.read_bytes())["checkpoint"]["prefix_verified"] and report.read_bytes() == original
    rewritten = complete().replace(b'"volume":"100"', b'"volume":"200"', 1)
    batchfile.write_bytes(rewritten)
    second_manifest.write_bytes(encoded(config(rewritten, cal)))
    bad = subprocess.run(
        args + ["--out", str(tmp_path / "must-not-be-created.json")], check=False, capture_output=True, env=env
    )
    assert bad.returncode == 2 and not (tmp_path / "must-not-be-created.json").exists()


def test_issue_examples_bounded_and_exact():
    a = evaluate(b"", symbols=[f"s{i:04d}" for i in range(500)])
    assert a["totals"]["due_missing_slots"] == 2000
    examples = a["slot_issue_examples"]["due_missing_slots"]
    assert len(examples) == 100
    assert examples[0] == {"symbol": "s0000", "minute_start": stamp(1, 30)}
    assert examples[-1] == {"symbol": "s0024", "minute_start": stamp(5, 1)}


def test_shared_desktop_online_minute_feed_roles_and_replay(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from test_online import client, wait_job

    from evoquant import online
    from evoquant.market_audit_ui import MINUTE_FEED
    from evoquant.studio2 import Studio2

    cal, data = calendar(), complete()
    sources = {
        "feed_manifest": tmp_path / "manifest.json",
        "feed_calendar": tmp_path / "calendar.json",
        "feed_batches": tmp_path / "batches.jsonl",
    }
    for key, payload in (("feed_manifest", encoded(config(data, cal))), ("feed_calendar", cal), ("feed_batches", data)):
        sources[key].write_bytes(payload)
    desktop = Studio2(tmp_path / "desktop")
    assert not desktop.run_action(MINUTE_FEED, {k: str(p) for k, p in sources.items()})["ok"]
    tokens = {k: desktop._tools._register_selection(MINUTE_FEED, k, p)["token"] for k, p in sources.items()}
    d = desktop.run_action(MINUTE_FEED, tokens)
    assert d["ok"], d
    assert d["result"]["rows"][0]["已验证实时连接"] == "否"
    artifact = tmp_path / "desktop" / "studio2-managed" / d["result"]["data"]["path"]
    again = desktop.run_action(
        MINUTE_FEED,
        {**tokens, "feed_verify": desktop._tools._register_selection(MINUTE_FEED, "feed_verify", artifact)["token"]},
    )
    assert again["ok"] and again["result"]["data"]["verified"]
    host = tmp_path / "host"
    online.initialize(host)
    auth = {"Authorization": "Bearer " + (host / "owner.token").read_text().strip()}
    with client(online.create_app(host)) as c:
        assert c.get("/api/v1/catalog").status_code == 401
        values = {}
        for k, p in sources.items():
            resp = c.post(
                f"/api/v1/upload/{MINUTE_FEED}/{k}",
                headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                content=p.read_bytes(),
            )
            assert resp.status_code == 200, resp.text
            values[k] = resp.json()["id"]
        resp = c.post(
            "/api/v1/jobs", headers=auth, json={"request_id": "a" * 32, "action": MINUTE_FEED, "values": values}
        )
        assert resp.status_code == 200, resp.text
        ident = resp.json()["id"]
        result = wait_job(c, ident, auth)
        assert result["status"] == "succeeded", result
        assert result["result"]["rows"][0]["已验证实时连接"] == "否"
        assert not result["result"]["receipt"]["live_market_prediction"]
        assert c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).content == artifact.read_bytes()
