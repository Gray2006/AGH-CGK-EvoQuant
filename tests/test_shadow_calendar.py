import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from evoquant.shadow_calendar import _timestamp, read_calendar, register_reference

ROOT = Path(__file__).parent.parent


def fixture(tmp_path):
    cal = {
        "schema": "evoquant.business-session-calendar/1",
        "source": "https://example.invalid/synthetic-calendar",
        "timezone": "UTC",
        "start": "2024-01-01",
        "end": "2024-04-30",
        "closed_weekdays": ["2024-01-01", "2024-02-05"],
        "availability": "next_open_session_utc_day_end",
        "observation_start": "2024-01-09",
        "observation_end": "2024-02-12",
    }
    path = tmp_path / "calendar.json"

    def write(c):
        path.write_text(json.dumps(c))
        return hashlib.sha256(path.read_bytes()).hexdigest()

    sha = write(cal)
    _, sessions = read_calendar(path, sha)
    stamp = [_timestamp(d) for d in sessions]
    data = json.loads((ROOT / "examples/financial_shadow_synthetic.json").read_text())
    start = 5
    sizes = 24
    end = start + sizes
    data["bars"] = [{"at": stamp[i], "available_at": stamp[i + 1], "close": str(100 + i)} for i in range(start, end)]
    data["train_size"] = 16
    cognition = data["cognition"]
    cognition["request"].update(as_of=stamp[end], matures_at=stamp[end + 1], phase="monitor")
    cognition["evidence"] = []
    cognition["experts"] = []
    return data, path, sha, cal, write


def test_valid_replay_and_scaled_alias_veto(tmp_path):
    d, p, h, _, _ = fixture(tmp_path)
    db = tmp_path / "audit.sqlite"
    a = register_reference(d, p, h, db)
    assert a["decision"] == "reference_audit_only" and not a["training_allowed"]
    first = db.read_bytes()
    assert register_reference(d, p, h, db) == a and db.read_bytes() == first
    shifted = copy.deepcopy(d)
    shifted["source"] = "other"
    for row in shifted["bars"]:
        row["close"] = str(int(row["close"]) * 10)
    with pytest.raises(ValueError, match="economic_path_reused"):
        register_reference(shifted, p, h, db)
    assert db.read_bytes() == first
    with sqlite3.connect(db) as c:
        assert c.execute("select count(*) from reference_calendar_events").fetchone() == (1,)


@pytest.mark.parametrize(
    "kind",
    ["missing", "extra", "reorder", "tz", "wrong_final", "nonbusiness", "maturity", "first_nonbusiness", "duplicate"],
)
def test_invalid_dates_no_ledger(tmp_path, kind):
    d, p, h, _, _ = fixture(tmp_path)
    db = tmp_path / "audit.sqlite"
    if kind == "missing":
        del d["bars"][8]
    elif kind == "extra":
        d["bars"].insert(8, copy.deepcopy(d["bars"][8]))
    elif kind == "reorder":
        d["bars"][6], d["bars"][7] = d["bars"][7], d["bars"][6]
    elif kind == "tz":
        d["bars"][6]["at"] = d["bars"][6]["at"].replace("+00:00", "+01:00")
    elif kind == "wrong_final":
        d["bars"][6]["available_at"] = d["bars"][6]["at"]
    elif kind == "nonbusiness":
        d["bars"][6]["at"] = "2024-01-20T23:59:59+00:00"
    elif kind == "maturity":
        d["cognition"]["request"]["matures_at"] = "2024-04-01T23:59:59+00:00"
    elif kind == "first_nonbusiness":
        d["bars"][0]["at"] = "2024-01-01T23:59:59+00:00"
    else:
        d["bars"][6] = copy.deepcopy(d["bars"][5])
    with pytest.raises(ValueError):
        register_reference(d, p, h, db)
    assert not db.exists()


@pytest.mark.parametrize(
    "key,value",
    [
        ("timezone", "Europe/Berlin"),
        ("closed_weekdays", ["2024-01-06"]),
        ("closed_weekdays", ["2024-02-05", "2024-01-01"]),
        ("availability", "same_day"),
        ("source", "file:///bad"),
    ],
)
def test_bad_calendar(tmp_path, key, value):
    d, p, h, cal, write = fixture(tmp_path)
    cal[key] = value
    h = write(cal)
    db = tmp_path / "audit.sqlite"
    with pytest.raises(ValueError):
        register_reference(d, p, h, db)
    assert not db.exists()


def test_wrong_sha_and_mixed_ledger(tmp_path):
    d, p, h, _cal, _write = fixture(tmp_path)
    db = tmp_path / "audit.sqlite"
    with pytest.raises(ValueError, match="digest"):
        register_reference(d, p, "0" * 64, db)
    assert not db.exists()
    with sqlite3.connect(db) as c:
        c.execute("create table arena_events (x)")
    before = db.read_bytes()
    with pytest.raises(ValueError, match="dedicated"):
        register_reference(d, p, h, db)
    assert db.read_bytes() == before


def test_rollback_and_tamper(tmp_path):
    d, p, h, _, _ = fixture(tmp_path)
    db = tmp_path / "audit.sqlite"
    register_reference(d, p, h, db)
    with sqlite3.connect(db) as c:
        c.execute("update reference_calendar_events set checksum='0'")
    before = db.read_bytes()
    with pytest.raises(ValueError, match="checksum"):
        register_reference(d, p, h, db)
    assert db.read_bytes() == before
