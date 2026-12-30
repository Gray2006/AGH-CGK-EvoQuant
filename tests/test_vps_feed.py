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
    assert "learning_wait" in first and "probe_wait" in first
    assert first["coverage"] == 0 and not (tmp_path / "training.sqlite").exists()
    first = process(encoded(feed), tmp_path, budget=2, probes=2)
    assert first["learning"]["new_training_receipts"] == 2
    feed["events"] = []
    second = process(encoded(feed), tmp_path, sessions=12, budget=32, probes=1)
    assert second["paper"]["completed_sessions"] == 24
    second = process(encoded(feed), tmp_path, budget=32, probes=1)
    assert first["exploration"]["new_probes"] == 2
    assert second["exploration"]["remaining_candidates"] == 12
    assert not second["exploration"]["holdout_accessed"]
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


def test_online_age_symbol_and_local_replay(tmp_path):
    from datetime import UTC, datetime

    feed = json.loads(demo())
    with pytest.raises(ValueError, match="60 分钟"):
        process(encoded(feed), tmp_path, online=True)
    feed["as_of"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with pytest.raises(ValueError, match="不匹配"):
        process(encoded(feed), tmp_path, online=True, target="CN_A/OTHER")
    r = process(encoded(feed), tmp_path, online=True, target="CN_A/DEMO")
    assert r["online"] and json.loads((tmp_path / r["report_file"]).read_bytes())["online"]
    historical = fixture()
    historical["as_of"] = feed["as_of"]
    with pytest.raises(ValueError, match="未更新"):
        process(encoded(historical), tmp_path, online=True, sessions=1)


def test_paper_cutoff_keeps_training_prefix_and_ignores_future_prices(tmp_path):
    pytest.importorskip("agh_cgk")
    feed = fixture()
    first = process(encoded(feed), tmp_path / "a", sessions=210, budget=2, probes=1)
    feed["events"] = []
    feed["valuations"] = []
    lines = feed["history"]["csv"].splitlines(True)
    lines[-1] = lines[-1].replace(",100000,", ",102000,")
    feed["history"]["csv"] = "".join(lines)
    second = process(encoded(feed), tmp_path / "b", sessions=210, budget=2, probes=1)
    assert first["history_id"] != second["history_id"]
    for k in ("as_of", "axes", "summary", "learning", "exploration", "robustness"):
        assert first[k] == second[k]
    assert first["robustness"]["status"] == "样本不足"
    assert first["as_of"] == first["paper"]["last_session"]["history_available_at"]


def test_a_share_disclosure_timing():
    from evoquant.cn_disclosures import announcements, annual
    from evoquant.market import _utc

    at = _utc("2025-03-26T08:00:00Z")
    raw = b"code,end,published,filing,net_income,equity,assets,liabilities,operating_cash_flow\n600000,2024-12-31,2025-03-24T11:00:00Z,A1,10,100,250,150,20\n600000,2024-12-31,2025-04-04T11:00:00Z,A2,50,100,250,150,20\n"
    report = annual(raw, "600000.SH", at)
    assert report["roe_pct"] == 10 and report["debt_pct"] == 60
    assert report["available"] == "2025-03-26T08:00:00Z"
    event = {
        "secCode": "600000",
        "announcementTime": int(at.timestamp()) * 1000,
        "announcementId": "123",
        "announcementTitle": "<em>年报</em>",
    }
    (news,) = announcements(encoded({"announcements": [event, {**event, "secCode": "000001"}]}), "600000.SH", at)
    assert news["impact"] is None and news["title"] == "年报"


def test_overfit_review_requires_both_gaps_and_latest_window():
    from copy import deepcopy

    from evoquant.research_review import robustness

    runs = {k: {"net_return": "0.02", "fills": 3, "risk_stopped": False} for k in ("candidate", "trend20", "hold")}
    runs["candidate"]["net_return"] = "0.03"
    fold = {
        "holdout_last": "2025-03-31",
        "selected_candidate": "x",
        "holdout": {"base": runs, "double_cost": deepcopy(runs)},
    }
    reports = [{"parameters": {"gap": g}, "folds": [deepcopy(fold) for _ in range(3)]} for g in (1, 5)]
    assert robustness(reports[:1])["status"] == "样本不足"
    assert robustness(reports)["status"] == "可人工复核"
    reports[-1]["folds"][-1]["holdout"]["double_cost"]["candidate"]["net_return"] = "0"
    assert robustness(reports)["status"] == "稳定性未通过"


def test_studio_online_report_and_target_lock(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    feed = json.loads(demo())
    feed["as_of"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = tmp_path / "current.json"
    path.write_bytes(encoded(feed))
    monkeypatch.setenv("EVO_VPS_TOKEN", "r" * 32)
    b = Studio2(tmp_path)
    with server(path, 0) as http:
        monkeypatch.setenv("EVO_VPS_ORIGIN", f"http://127.0.0.1:{http.server_port}")
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            values = {"feed_mode": "VPS 在线拉取", "target": "CN_A/DEMO"}
            response = b.run_action("vps-brief", values)
            assert response["ok"], response
            data = response["result"]["data"]
            assert data["online"]
            saved = tmp_path / "studio2-managed" / "feed-cache" / data["text_report"]
            assert "远帆智造" in saved.read_text(encoding="utf-8")
            feed["symbol"] = "CHANGED"
            path.write_bytes(encoded(feed))
            assert not b.run_action("vps-brief", values)["ok"]
        finally:
            http.shutdown()
            thread.join()


def test_mining_to_active_exploration_resume(tmp_path):
    pytest.importorskip("agh_cgk")
    raw=encoded(fixture())
    first=process(raw,tmp_path,probes=3,evolve=True,sessions=240,paper_strategy="buffered")
    assert first["paper"]["strategy"]=="buffered" and "protection" in first["paper"]
    x=first["exploration"]
    assert x["mining"]["candidates"]==48 and x["measured"]==3 and not x["holdout_accessed"]
    assert (tmp_path/x["mining"]["report"]).is_file()
    y=process(raw,tmp_path,probes=2,evolve=True)["exploration"]
    assert y["measured"]==5 and y["new_probes"]==2
    assert x["mining"]==y["mining"]
