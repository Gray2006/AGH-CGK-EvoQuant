import json
from copy import deepcopy
from datetime import datetime

import pytest

from evoquant.session_clock import SCHEMA, SessionClock, main


def dt(value):
    return datetime.fromisoformat(value)


def china():
    # Synthetic test fixture, drawn from a bounded calendar pattern, not a licensed market feed.
    return {
        "schema": SCHEMA,
        "market": "CN_A",
        "source": "synthetic explicit sessions",
        "known_at": "2026-12-01T00:00:00Z",
        "first_day": "2026-12-31",
        "last_day": "2027-01-05",
        "sessions": [
            {
                "date": day,
                "intervals": [[f"{day}T01:30:00Z", f"{day}T03:30:00Z"], [f"{day}T05:00:00Z", f"{day}T07:00:00Z"]]
                if open_
                else [],
            }
            for day, open_ in [
                ("2026-12-31", True),
                ("2027-01-01", False),
                ("2027-01-02", False),
                ("2027-01-03", False),
                ("2027-01-04", True),
                ("2027-01-05", True),
            ]
        ],
    }


@pytest.mark.parametrize(
    "stamp,expected",
    [
        ("2026-12-30T06:00:00Z", "unknown"),
        ("2026-12-31T01:29:59Z", "before_open"),
        ("2026-12-31T01:30:00Z", "open"),
        ("2026-12-31T03:30:00Z", "session_break"),
        ("2026-12-31T05:00:00Z", "open"),
        ("2026-12-31T07:00:00Z", "after_close"),
        ("2027-01-01T03:00:00Z", "closed_date"),
        ("2027-01-03T03:00:00Z", "closed_date"),
        ("2027-01-04T03:00:00Z", "open"),
        ("2027-01-06T03:00:00Z", "unknown"),
    ],
)
def test_calendar_states(stamp, expected):
    assert SessionClock.from_dict(china()).state(dt(stamp)) == expected


def test_recent_does_not_mean_current_interval():
    cal = SessionClock.from_dict(china())
    now = dt("2027-01-04T05:00:30Z")
    assert cal.assess(now, dt("2027-01-04T04:59:59Z"))["source_status"] == "recent"
    assert not cal.assess(now, dt("2027-01-04T04:59:59Z"))["eligible_current_interval"]
    assert cal.assess(now, dt("2027-01-04T05:00:00Z"))["eligible_current_interval"]
    assert not cal.assess(now, dt("2027-01-04T05:00:31Z"))["eligible_current_interval"]
    assert cal.assess(now, dt("2027-01-04T05:00:31Z"))["source_status"] == "clock_skew"
    assert cal.assess(now, None)["source_status"] == "unavailable"
    assert cal.assess(now, dt("2027-01-04T03:00:00Z"))["source_status"] == "stale"
    closed = cal.assess(dt("2027-01-01T03:00:00Z"), dt("2026-12-31T07:00:00Z"))
    assert closed["calendar_state"] == "closed_date" and closed["source_status"] == "stale"
    assert not closed["eligible_current_interval"]


def test_outcome_counts_sessions_and_cutoff():
    cal = SessionClock.from_dict(china())
    assert cal.outcome_day("2026-12-31", 1, as_of=dt("2027-01-04T06:59:59Z")) is None
    assert cal.outcome_day("2026-12-31", 1, as_of=dt("2027-01-04T07:00:00Z")) == "2027-01-04"
    assert cal.outcome_day("2026-12-31", 2, as_of=dt("2027-01-05T07:00:00Z")) == "2027-01-05"
    assert cal.outcome_day("2026-12-31", 3, as_of=dt("2027-01-09T07:00:00Z")) is None
    with pytest.raises(ValueError):
        cal.outcome_day("2027-01-01", 1, as_of=dt("2027-01-04T07:00:00Z"))


def test_publication_vintage_prevents_hindsight():
    obj = china()
    obj["known_at"] = "2027-01-04T10:00:00Z"
    cal = SessionClock.from_dict(obj)
    assert cal.state(dt("2027-01-04T03:00:00Z")) == "unknown"
    assert cal.outcome_day("2026-12-31", 1, as_of=dt("2027-01-04T07:00:00Z")) is None


@pytest.mark.parametrize(
    "market,day,interval,open_at",
    [
        ("US_EQUITY", "2027-01-04", ["2027-01-04T14:30:00Z", "2027-01-04T21:00:00Z"], "2027-01-04T14:30:00Z"),
        ("US_EQUITY", "2027-07-06", ["2027-07-06T13:30:00Z", "2027-07-06T20:00:00Z"], "2027-07-06T13:30:00Z"),
        ("HK_EQUITY", "2027-01-04", ["2027-01-04T01:30:00Z", "2027-01-04T04:00:00Z"], "2027-01-04T01:30:00Z"),
        ("CRYPTO_SPOT", "2027-01-04", ["2027-01-04T00:00:00Z", "2027-01-05T00:00:00Z"], "2027-01-04T00:00:00Z"),
    ],
)
def test_market_specific_zones(market, day, interval, open_at):
    obj = china()
    obj.update(market=market, first_day=day, last_day=day, sessions=[{"date": day, "intervals": [interval]}])
    assert SessionClock.from_dict(obj).state(dt(open_at)) == "open"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x["sessions"].pop(1),
        lambda x: x["sessions"].__setitem__(1, deepcopy(x["sessions"][0])),
        lambda x: x["sessions"][0]["intervals"].reverse(),
        lambda x: x["sessions"][0]["intervals"][0].__setitem__(0, "2026-12-31T01:30:00+00:00"),
        lambda x: x["sessions"][0]["intervals"][1].__setitem__(0, "2026-12-31T03:29:00Z"),
        lambda x: x["sessions"][0]["intervals"][0].__setitem__(0, "2026-12-30T01:30:00Z"),
        lambda x: x.__setitem__("market", "unknown"),
        lambda x: x.__setitem__("source", ""),
    ],
)
def test_reject_incomplete_or_invalid_schedule(mutation):
    obj = china()
    mutation(obj)
    with pytest.raises(ValueError):
        SessionClock.from_dict(obj)


def test_cli(tmp_path, capsys):
    p = tmp_path / "calendar.json"
    p.write_text(json.dumps(china()))
    assert main([str(p), "--as-of", "2027-01-04T07:00:00Z", "--issued-on", "2026-12-31"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["outcome_day"] == "2027-01-04" and result["calendar_state"] == "after_close"
    p.write_text('{"schema":"a","schema":"b"}')
    with pytest.raises(SystemExit):
        main([str(p), "--as-of", "2027-01-04T07:00:00Z"])
