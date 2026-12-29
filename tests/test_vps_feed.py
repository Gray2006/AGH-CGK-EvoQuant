import csv
import io
import json
from dataclasses import asdict
from threading import Thread

import pytest

from evoquant.briefing import assess, demo
from evoquant.history import HISTORY_FIELDS
from evoquant.market import FIELDS, mechanism_fixtures
from evoquant.report import encoded
from evoquant.studio2 import Studio2
from evoquant.vps_feed import fetch, process, server


def fixture():
    profile, raw = mechanism_fixtures(240)["US_EQUITY"]
    feed = json.loads(demo())
    history, calendar = io.StringIO(), io.StringIO()
    writer = csv.DictWriter(history, fieldnames=HISTORY_FIELDS)
    writer.writeheader()
    days = csv.writer(calendar)
    days.writerow(FIELDS[:6])
    for row in csv.DictReader(io.StringIO(raw.decode())):
        prices = [float(row[k]) for k in ("open", "close")]
        row.update(high=str(max(prices)), low=str(min(prices)), available_at=row["close_at"])
        writer.writerow(row)
        days.writerow([row[k] for k in FIELDS[:6]])
    feed.update(
        symbol=profile.instrument,
        market=profile.market,
        history={
            "revision": "fixture-1",
            "profile": asdict(profile),
            "csv": history.getvalue(),
            "calendar": calendar.getvalue(),
        },
    )
    return feed


def test_cutoff_conflict_and_missing_data():
    feed = json.loads(demo())
    report, _ = assess(demo())
    assert report["coverage"] == 6 and report["axes"][1]["conflict"]
    feed["events"][0]["expires"] = feed["as_of"]
    feed["events"][1]["available"] = "2025-04-01T00:00:00Z"
    result, _ = assess(encoded(feed))
    assert result["coverage"] == 5 and result["excluded"] == 2
    assert result["axes"][0]["score"] is None and result["axes"][1]["score"] == -30
    feed["events"].append(feed["events"][-1])
    with pytest.raises(ValueError, match="重复"):
        assess(encoded(feed))
    with pytest.raises(ValueError):
        assess(b'{"schema":"1","schema":"2"}')


def test_authenticated_local_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "feed.json"
    path.write_bytes(demo())
    monkeypatch.setenv("EVO_VPS_TOKEN", "a" * 32)
    with server(path, 0) as http:
        monkeypatch.setenv("EVO_VPS_ORIGIN", f"http://127.0.0.1:{http.server_port}")
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            assert fetch() == demo()
            monkeypatch.setenv("EVO_VPS_TOKEN", "b" * 32)
            with pytest.raises(ValueError):
                fetch()
            monkeypatch.setenv("EVO_VPS_ORIGIN", "http://example.org")
            with pytest.raises(ValueError):
                fetch()
        finally:
            http.shutdown()
            thread.join()


def test_studio_and_bound_resume(tmp_path):
    pytest.importorskip("agh_cgk")
    b = Studio2(tmp_path)
    assert b.run_action("vps-brief", {})["result"]["data"]["coverage"] == 6
    feed = fixture()
    first = process(encoded(feed), tmp_path, sessions=12, budget=2, probes=2)
    assert first["paper"]["completed_sessions"] == 12
    assert first["learning"]["new_training_receipts"] == 2
    feed["events"] = []
    second = process(encoded(feed), tmp_path, sessions=12, budget=32, probes=1)
    assert first["exploration"]["new_probes"] == 2
    assert second["exploration"]["remaining_candidates"] == 12
    assert not second["exploration"]["holdout_accessed"]
    assert second["paper"]["completed_sessions"] == 24
    assert second["learning"]["new_training_receipts"] == 16
    assert second["learning"]["report_sha256"] == first["learning"]["report_sha256"]
    assert process(encoded(feed), tmp_path, budget=32)["learning"]["new_training_receipts"] == 0
    feed["symbol"] = "OTHER"
    with pytest.raises(ValueError, match="标的"):
        process(encoded(feed), tmp_path, sessions=1)


def test_pack_preserves_frozen_history_across_context_updates(tmp_path):
    from evoquant.vps_feed import pack

    feed = fixture()
    first = process(encoded(feed), tmp_path, sessions=5)
    folder = tmp_path / "history" / first["history_id"]
    calendar = tmp_path / "days.csv"
    calendar.write_bytes(feed.pop("history")["calendar"].encode())
    feed["as_of"] = "2025-04-04T00:00:00Z"
    result = process(pack(encoded(feed), folder, calendar), tmp_path, sessions=7)
    assert result["history_id"] == first["history_id"]
    assert result["paper"]["completed_sessions"] == 12
    feed["as_of"] = "2025-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="晚于"):
        pack(encoded(feed), folder, calendar)


def test_studio_local_replay_and_no_implicit_fetch(tmp_path, monkeypatch):
    from evoquant import vps_feed

    def unexpected():
        raise AssertionError("offline modes cannot fetch")

    monkeypatch.setattr(vps_feed, "fetch", unexpected)
    b = Studio2(tmp_path)
    path = tmp_path / "brief.json"
    path.write_bytes(demo())
    token = b._tools._register_selection("vps-brief", "brief", path)["token"]
    result = b.run_action("vps-brief", {"brief": token, "feed_mode": "本地快照"})
    assert result["ok"] and result["result"]["data"]["mode"] == "本地快照"
    assert not b.run_action("vps-brief", {"feed_mode": "本地快照"})["ok"]
    assert not b.run_action("vps-brief", {"sessions": "1"})["ok"]


def test_holdout_revision_does_not_restart_probes(tmp_path):
    pytest.importorskip("agh_cgk")
    feed = fixture()
    before = process(encoded(feed), tmp_path, probes=2)
    rows = list(csv.DictReader(io.StringIO(feed["history"]["csv"])))
    rows[-1]["volume"] = str(int(rows[-1]["volume"]) + 1)
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=HISTORY_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    feed["history"]["csv"] = stream.getvalue()
    after = process(encoded(feed), tmp_path, probes=2)
    assert before["history_id"] != after["history_id"]
    assert after["exploration"]["remaining_candidates"] == 11


def test_continuous_append_rejects_rewrites(tmp_path):
    feed = fixture()
    full = encoded(feed)
    for k in ("calendar", "csv"):
        feed["history"][k] = "".join(feed["history"][k].splitlines(True)[:201])
    short = encoded(feed)
    first = process(short, tmp_path, sessions=256, continuous=True)["paper"]
    second = process(full, tmp_path, sessions=256, continuous=True)["paper"]
    assert first["binding"] == second["binding"]
    assert second["new_sessions"] == 40
    assert second["last_session"] == process(full, tmp_path, sessions=256)["paper"]["last_session"]
    with pytest.raises(ValueError, match="修订"):
        process(short, tmp_path, sessions=1, continuous=True)
    revised = json.loads(full)
    revised["history"]["csv"] = revised["history"]["csv"].replace(",100000,", ",100001,", 1)
    with pytest.raises(ValueError, match="修订"):
        process(encoded(revised), tmp_path, sessions=1, continuous=True)
    assert process(full, tmp_path, sessions=1, continuous=True)["paper"]["new_sessions"] == 0


def test_event_window_starts_after_release_and_respects_paper_progress(tmp_path):
    feed = fixture()
    days = list(csv.DictReader(io.StringIO(feed["history"]["csv"])))
    event = feed["events"][1]
    event.update(published=days[5]["open_at"], available=days[5]["open_at"], expires=days[8]["close_at"])
    first = process(encoded(feed), tmp_path, sessions=10)
    assert first["event_windows"] == []
    later = process(encoded(feed), tmp_path, sessions=1)
    (window,) = later["event_windows"]
    assert window["entry"] == days[6]["date"] and window["exit"] == days[10]["date"]
    assert process(encoded(feed), tmp_path)["event_windows"] == [window]


def test_valuation_cutoff_loss_and_peer_count():
    feed = json.loads(demo())
    assert assess(demo())[0]["valuation"]["pe"]["median"] == 22
    own, _, other = feed["valuations"]
    own["annual_profit"] = -5
    other["available"] = "2025-04-10T00:00:00Z"
    result = assess(encoded(feed))[0]["valuation"]
    assert result["pe"]["multiple"] is None
    assert result["pb"]["n"] == 1 and result["pb"]["median"] is None


def test_rss_items_not_neutral_votes_and_dtd_rejected():
    from evoquant.company import rss
    from evoquant.market import _utc

    raw = b"<rss><channel><title>Press</title><item><title>A</title><pubDate>Sat, 29 Mar 2025 11:00:00 GMT</pubDate></item></channel></rss>"
    feed = json.loads(demo())
    feed["events"] = rss(raw, _utc(feed["as_of"]))
    news = assess(encoded(feed))[0]["axes"][1]
    assert news["count"] == 1 and news["score"] is None
    with pytest.raises(ValueError):
        rss(b"<!DOCTYPE rss>" + raw, _utc(feed["as_of"]))


def test_sec_annual_accession_and_timing():
    from evoquant.company import sec
    from evoquant.market import _utc

    tags = {}
    for tag, val in (
        ("StockholdersEquity", 80),
        ("Assets", 200),
        ("Liabilities", 120),
        ("NetIncomeLoss", 8),
        ("NetCashProvidedByUsedInOperatingActivities", 14),
    ):
        tags[tag] = {
            "units": {
                "USD": [
                    {
                        "form": "10-K",
                        "accn": "A",
                        "filed": "2025-02-01",
                        "start": "2024-01-01",
                        "end": "2024-12-31",
                        "val": val,
                    }
                ]
            }
        }
    data = {"cik": 1, "entityName": "Sample", "facts": {"us-gaap": tags}}
    received = _utc("2025-02-02T10:00:00Z")
    report = sec(encoded(data), "0000000001", received)
    assert report["roe_pct"] == 10 and report["debt_pct"] == 60
    with pytest.raises(ValueError):
        sec(encoded(data), "0000000001", _utc("2025-02-01T22:00:00Z"))
    tags["Assets"]["units"]["USD"][0]["accn"] = "B"
    with pytest.raises(ValueError):
        sec(encoded(data), "0000000001", received)
