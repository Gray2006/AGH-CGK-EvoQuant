import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from evoquant import fund_daily as d


def sample(day):
    rows = {str(i): [1000 + day * 10, 1010 + day * 10, 1000 + day * 10, 200000000, "普通"] for i in range(8)}
    rows["8"] = [1000, 1010, 1000, 1000000000, "ST异常"]
    rows["9"] = [1000, 1010, 1000, 300, "低流动"]
    return {"total": 10, "rows": rows}


def test_recovery(tmp_path):
    d.run(tmp_path, "均衡", refresh=False)
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        for i in range(40):
            day = (datetime(2025, 1, 1) + timedelta(days=i)).date().isoformat()
            records = d.advance(db, day, sample(i), "均衡")
        assert len(d.advance(db, day, sample(i), "均衡")) == 40
        first = records[0]["products"]["均衡"]
        assert not first["positions"] and not set(first["selected"]) & {"8", "9"}
        second = records[1]["products"]["均衡"]
        assert second["positions"] == first["plan"] and second["fees"] > 0
        assert not d.review(records)["model_calls"]
        with pytest.raises(ValueError):
            d.advance(db, day, sample(0), "均衡")
    report = d.run(tmp_path, "均衡", refresh=False)
    assert report["sessions"] == 40 and report["periods"]["近一年"] is None
    assert report["periods"]["近一月"] > 0 and report["learning"]["scored"] == 29
    assert not report["execution_enabled"]
    assert d.run(tmp_path, "稳健", refresh=False)["sessions"] == 0
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        db.execute("UPDATE nav SET payload=? WHERE day=?", (json.dumps({}).encode(), day))
    with pytest.raises(ValueError):
        d.run(tmp_path, "均衡", refresh=False)


def test_missing_held_security():
    a = d.settle(None, sample(0)["rows"], "均衡", 100)
    b = d.settle(a, sample(1)["rows"], "均衡", 100)
    rows = sample(2)["rows"]
    del rows[next(iter(b["positions"]))]
    with pytest.raises(ValueError):
        d.settle(b, rows, "均衡", 100)


def test_complete_scan(monkeypatch):
    now = datetime(2025, 1, 2, 16, tzinfo=d.CN)

    def page(n):
        return {
            "total": 3000,
            "diff": [
                {
                    "f12": str(600000 + 100 * (n - 1) + i),
                    "f13": 1,
                    "f14": "证券",
                    "f124": int(now.timestamp()),
                    "f2": 11,
                    "f17": 10,
                    "f18": 10,
                    "f6": 100000000,
                }
                for i in range(100)
            ],
        }

    monkeypatch.setattr(d.time, "sleep", lambda _: None)
    monkeypatch.setattr(d, "page", page)
    assert len(d.scan(now)["rows"]) == 3000
    with pytest.raises(ValueError):
        d.scan(now + timedelta(days=1))
    monkeypatch.setattr(d, "page", lambda n: page(1))
    with pytest.raises(ValueError):
        d.scan(now)


def test_scheduler_once_and_cache(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 2, 16, tzinfo=d.CN)

    monkeypatch.setattr(d, "datetime", Clock)
    calls = []

    def fetch(now):
        calls.append(now)
        return sample(0)

    monkeypatch.setattr(d, "scan", fetch)
    assert d.run(tmp_path, "稳健")["sessions"] == 1
    assert d.run(tmp_path, "稳健")["sessions"] == 1
    assert d.run(tmp_path, "动态")["sessions"] == 1
    assert len(calls) == 1
