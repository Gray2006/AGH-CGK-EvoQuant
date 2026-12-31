import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from evoquant import prospective
from evoquant.public_history import record, verify

START = datetime(2019, 1, 1, tzinfo=UTC)


def add(root, monkeypatch, n, lag=0):
    monkeypatch.setattr(prospective, "_now", lambda: START + timedelta(days=n - 1 + lag))
    rows = [((START + timedelta(days=i)).date().isoformat(), 100 + i % 7) for i in range(n)]
    return record(root, "IBM", rows, 0, "f" * 64)["prospective"]


def test_endpoint_only_and_nonoverlap(tmp_path, monkeypatch):
    first = add(tmp_path, monkeypatch, 96)
    assert first == add(tmp_path, monkeypatch, 96, 1)
    assert [s["issued"] for s in first["scores"]] == [1, 1]
    second = add(tmp_path, monkeypatch, 98)
    assert second["latest"]["previous"] == first["receipt_id"]
    assert [s["issued"] for s in second["scores"]] == [2, 1]
    assert [s["scored"] for s in second["scores"]] == [1, 0]
    assert second["scores"][0]["brier"] == pytest.approx((first["scores"][0]["pending"]["probability"] - 1) ** 2)
    last = add(tmp_path, monkeypatch, 101)
    assert [s["scored"] for s in last["scores"]] == [2, 1]
    assert last == verify(tmp_path, "IBM")["prospective"]
    assert not last["deployment_allowed"] and not last["independence_verified"]


def test_backfill_and_stale(tmp_path, monkeypatch):
    assert not add(tmp_path, monkeypatch, 96, 8)["latest"]["forecasts"]
    add(tmp_path, monkeypatch, 105, 1)
    later = add(tmp_path, monkeypatch, 110)
    assert all(s["scored"] == 0 and s["excluded_backfill"] == 1 for s in later["scores"])
    assert later["stale_batches"] == 1


@pytest.mark.parametrize(
    "sql", ["UPDATE observation_batches SET source='bad' WHERE n=96", "DELETE FROM observation_batches WHERE n=97"]
)
def test_damage_rolls_back_refresh(tmp_path, monkeypatch, sql):
    add(tmp_path, monkeypatch, 96)
    add(tmp_path, monkeypatch, 97)
    with closing(sqlite3.connect(tmp_path / "studio2-managed/public-history.sqlite")) as db:
        with db:
            db.execute(sql)
        with pytest.raises(ValueError, match="forecast"):
            verify(tmp_path, "IBM")
        with pytest.raises(ValueError, match="forecast"):
            add(tmp_path, monkeypatch, 98)
        assert db.execute("SELECT count(*) FROM quotes").fetchone()[0] == 97


def test_legacy_replay_never_backdates(tmp_path, monkeypatch):
    add(tmp_path, monkeypatch, 96)
    with closing(sqlite3.connect(tmp_path / "studio2-managed/public-history.sqlite")) as db, db:
        db.execute("DROP TABLE observation_heads")
        db.execute("DROP TABLE observation_batches")
    assert verify(tmp_path, "IBM")["prospective"]["batches"] == 0
    assert add(tmp_path, monkeypatch, 106)["batches"] == 1
