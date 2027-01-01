import json
import sqlite3
from datetime import datetime

import pytest
from test_fund_daily import sample
from test_session_clock import china

from evoquant import fund_daily as d
from evoquant.session_clock import SessionClock


@pytest.fixture
def schedule(monkeypatch):
    class Clock(datetime):
        current = "2027-01-01T15:15:00+08:00"

        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(cls.current).astimezone(tz)

    monkeypatch.setattr(d, "datetime", Clock)
    monkeypatch.setattr(d.time, "time", lambda: Clock.now(d.CN).timestamp())
    monkeypatch.delenv("EVO_REQUIRE_DUAL", raising=False)
    return Clock, SessionClock.from_dict(china())


def seed(root):
    d.run(root, "均衡", refresh=False)
    with sqlite3.connect(root / "daily-simulation.sqlite") as db:
        market = sample(0)
        d.advance(db, "2026-12-31", market, "均衡")
        db.execute("INSERT INTO observation VALUES(?,?,?,?,?)", ("均衡", "2026-12-31", 1, 0, "seed"))


def test_holiday_unknown_reopen(tmp_path, monkeypatch, schedule):
    clock, cal = schedule
    seed(tmp_path)
    calls = []

    def select(*args, **kwargs):
        calls.append(args[0].date().isoformat())
        return None, [["fixture", "missing"]]

    monkeypatch.setattr(d.market_sources, "select", select)
    path = tmp_path / "daily-simulation.sqlite"
    initial = path.read_bytes()
    for schedule_arg, status in [(cal, "休市"), (None, "日历未知")]:
        result = d.run(tmp_path, "均衡", session_clock=schedule_arg)
        assert result["status"].startswith(status)
        assert result["sessions"] == 1 and not result["execution_enabled"]
    assert path.read_bytes() == initial and not calls
    assert result["calendar_operations"]["missing_sessions"] is None
    closed = d.run(tmp_path, "均衡", session_clock=cal)
    assert closed["calendar_operations"]["expected_sessions"] == 1
    assert closed["calendar_operations"]["missing_sessions"] == 0
    assert closed["operations"]["missing_weekdays"] == 1  # legacy denominator unchanged
    clock.current = "2027-01-04T15:15:00+08:00"
    unavailable = d.run(tmp_path, "均衡", session_clock=cal)
    assert unavailable["status"].startswith("行情校验暂停")
    assert unavailable["sessions"] == 1 and calls == ["2027-01-04"]
    assert unavailable["calendar_operations"]["unsettled_sessions"] == 1
    assert unavailable["calendar_operations"]["expected_sessions"] == 2
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT day,settled FROM observation ORDER BY day").fetchall() == [
            ("2026-12-31", 1),
            ("2027-01-04", 0),
        ]
    clock.current = "2027-01-06T15:15:00+08:00"
    assert d.run(tmp_path, "均衡", session_clock=cal)["calendar_state"] == "unknown"
    assert calls == ["2027-01-04"]


def test_valid_reopen_separate(tmp_path, monkeypatch, schedule):
    clock, cal = schedule
    seed(tmp_path)
    clock.current = "2027-01-04T15:15:00+08:00"
    calls = []

    def select(*args, **kwargs):
        calls.append(1)
        return sample(1), []

    monkeypatch.setattr(d.market_sources, "select", select)
    result = d.run(tmp_path, "均衡", session_clock=cal)
    assert result["sessions"] == 2 and result["calendar_operations"]["unsettled_sessions"] == 0
    assert result["calendar_operations"]["missing_sessions"] == 0
    assert d.run(tmp_path, "均衡", session_clock=cal)["sessions"] == 2
    assert calls == [1]


@pytest.mark.parametrize(
    "after,verified,scored,reason",
    [
        ("2027-01-04", True, 1, None),
        ("2027-01-05", True, 0, "different_horizon"),
        ("2027-01-04", False, 0, "unverified_positions"),
    ],
)
def test_forward_horizon(schedule, after, verified, scored, reason):
    clock, cal = schedule
    clock.current = "2027-01-05T15:15:00+08:00"
    records = [
        {
            "day": "2026-12-31",
            "equity": 10,
            "forecast": {"model": "nav-direction-v1", "through": "2026-12-31", "up": 0.3},
            "challenger": {"model": "direction-transition-v1", "through": "2026-12-31", "up": 0.6},
            "unverified_positions": [],
            "products": {"x": {"positions": {"x": 1}}},
        },
        {
            "day": after,
            "equity": 11,
            "unverified_positions": [] if verified else ["x"],
            "products": {"x": {"positions": {"x": 1}}},
        },
    ]
    legacy = d.forward_scores(records)
    assert legacy["scored"] == legacy["paired"] == 1
    strict = d.calendar_forward_scores(records, cal, clock.now(d.CN))
    assert strict["scored"] == strict["paired"] == scored
    if reason:
        assert strict["excluded"][reason] == 1
    else:
        assert strict["paired_challenger"] == pytest.approx(0.16)


def test_unknown_future_calendar(tmp_path, monkeypatch, schedule):
    _clock, _ = schedule
    obj = china()
    obj["known_at"] = "2027-01-04T10:00:00Z"
    cal = SessionClock.from_dict(obj)
    monkeypatch.setattr(d.market_sources, "select", lambda *a, **kw: pytest.fail("provider call"))
    assert d.run(tmp_path, "均衡", session_clock=cal)["calendar_state"] == "unknown"


def test_cli_actual(tmp_path, monkeypatch, schedule, capsys):
    import sys

    path = tmp_path / "calendar.json"
    path.write_text(json.dumps(china()))
    monkeypatch.setattr(d.market_sources, "select", lambda *a, **kw: pytest.fail("provider call"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["fund_daily", "--workspace", str(tmp_path), "--preference", "均衡", "--session-calendar", str(path)],
    )
    d.main()
    result = json.loads(capsys.readouterr().out)
    assert all(v["calendar_state"] == "closed_date" and v["sessions"] == 0 for v in result.values())
