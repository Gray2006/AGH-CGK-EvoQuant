import json
from copy import deepcopy

import pytest
from test_market_scan import raw

from evoquant import intraday_snapshot as s
from evoquant import market_scan as ms
from evoquant.cli import main
from evoquant.report import encoded

DAY = "2026-01-05"


def fixture(time="02:00:00", tick="01:59:50", receive=None, kind="declared_full"):
    stamp = lambda t: DAY + "T" + t + "Z"
    receive = receive or time
    cfg = {
        "schema": s.SCHEMA,
        "session": DAY,
        "as_of": stamp(time),
        "calendar": [DAY],
        "scope": "mainboard",
        "dataset_kind": kind,
        "source": "local:fixture",
        "roster_source": "dated synthetic test roster",
        "batches": [
            {"id": k, "status": "ok", "requested_at": stamp(receive), "received_at": stamp(receive)} for k in s.MARKETS
        ],
    }
    roster = []
    quotes = []
    for market, base in [("SH", 600001), ("SZ", 1)]:
        for i in range(500):
            symbol = f"{base + i:06d}"
            sector = "one" if i < 250 else "two"
            roster.append([DAY, symbol, sector, "normal", DAY + "T00:00:00Z"])
            quotes.append(
                [DAY, symbol, market, stamp(tick), "10", "10", "11", "9", "11" if i % 2 else "9", "1000", "10000"]
            )
    return cfg, roster, quotes


def evaluate(c, r, q):
    return s.evaluate(c, raw(ms.ROSTER, r), raw(s.BAR, q))


def test_full_display_is_not_final_bar_or_model_input():
    cfg, r, q = fixture()
    v = evaluate(cfg, r, q)
    assert v["state"] == "live_display_snapshot" and v["phase"] == "morning_open"
    assert v["market"]["expected"] == 1000 and v["market"]["fresh"] == 1000
    assert v["market"]["breadth"]["positive"] == 500 and v["market"]["breadth"]["negative"] == 500
    assert not v["finalized_daily_research_eligible"] and not v["intraday_model_validated"]
    with pytest.raises(ValueError):
        ms.scan(cfg, raw(ms.ROSTER, r), raw(s.BAR, q))


def test_lunch_reopen_and_closed_state_not_live():
    cfg, r, q = fixture("04:00:00", "03:29:55")
    v = evaluate(cfg, r, q)
    assert v["phase"] == "lunch_break" and v["state"] == "nonlive_session_snapshot"
    cfg, r, q = fixture("05:00:05", "03:29:55")
    v = evaluate(cfg, r, q)
    assert v["phase"] == "afternoon_open" and v["state"] == "stale_or_incomplete" and v["market"]["stale"] == 1000
    cfg, r, q = fixture("05:00:05", "05:00:01")
    assert evaluate(cfg, r, q)["state"] == "live_display_snapshot"
    cfg, r, q = fixture("07:05:00", "06:59:55")
    v = evaluate(cfg, r, q)
    assert (
        v["phase"] == "after_close"
        and v["state"] == "nonlive_session_snapshot"
        and not v["finalized_daily_research_eligible"]
    )


def test_missing_batch_and_coverage_no_false_breadth():
    cfg, r, q = fixture()
    cfg["batches"][1] = {"id": "SZ", "status": "failed", "requested_at": None, "received_at": None}
    v = evaluate(cfg, r, q[:500])
    assert v["market"]["missing"] == 500 and not v["both_batches_ok"]
    assert v["market"]["breadth"] is None and v["state"] == "stale_or_incomplete"
    cfg, r, q = fixture()
    q = q[:-26]
    v = evaluate(cfg, r, q)
    assert v["market"]["coverage"] > 0.95 and v["exchanges"]["SZ"]["coverage"] < 0.95
    assert v["state"] == "stale_or_incomplete" and v["market"]["breadth"] is None


def test_stale_and_skew_and_unknown_sector():
    cfg, r, q = fixture()
    q[0][3] = DAY + "T01:55:00Z"
    v = evaluate(cfg, r, q)
    assert v["market"]["stale"] == 1 and v["market"]["fresh"] == 999
    cfg, r, q = fixture()
    cfg["batches"][0]["requested_at"] = cfg["batches"][0]["received_at"] = DAY + "T01:58:00Z"
    for x in q[:500]:
        x[3] = DAY + "T01:57:59Z"
    v = evaluate(cfg, r, q)
    assert v["batch_receipt_skew_seconds"] == 120 and v["state"] == "stale_or_incomplete"
    cfg, r, q = fixture()
    r[0][2] = "UNKNOWN-600001"
    v = evaluate(cfg, r, q)
    assert v["unknown_sector_present"] and v["state"] == "stale_or_incomplete"


def test_bad_timestamp_wrong_batch_and_duplicate_rejected():
    cfg, r, q = fixture()
    wrong = deepcopy(q)
    wrong[0][2] = "SZ"
    with pytest.raises(ValueError):
        evaluate(cfg, r, wrong)
    future = deepcopy(q)
    future[0][3] = DAY + "T02:00:01Z"
    with pytest.raises(ValueError):
        evaluate(cfg, r, future)
    with pytest.raises(ValueError):
        evaluate(cfg, r, [*q, q[0]])
    cfg["calendar"] = ["2026-01-06"]
    v = evaluate(cfg, r, q)
    assert v["phase"] == "non_session" and v["state"] == "stale_or_incomplete"


def test_cli_exact_verification_and_sample_not_whole_market(tmp_path):
    cfg, r, q = fixture(kind="synthetic")
    m, rp, qp, o = [tmp_path / x for x in ("m.json", "r.csv", "q.csv", "out.json")]
    m.write_text(json.dumps(cfg))
    rp.write_bytes(raw(ms.ROSTER, r))
    qp.write_bytes(raw(s.BAR, q))
    cmd = ["intraday-snapshot", "--manifest", str(m), "--roster", str(rp), "--snapshots", str(qp)]
    assert main([*cmd, "--out", str(o)]) == 0
    a = json.loads(o.read_bytes())
    assert a["state"] == "stale_or_incomplete"
    assert main([*cmd, "--verify", str(o)]) == 0
    a["state"] = "live_display_snapshot"
    o.write_bytes(encoded(a))
    assert main([*cmd, "--verify", str(o)]) == 2
