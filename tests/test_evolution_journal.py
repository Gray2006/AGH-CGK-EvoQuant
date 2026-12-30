import json
import sqlite3
from dataclasses import replace

import pytest
from test_online import client, wait_job

from evoquant import online
from evoquant.engine import Config
from evoquant.evolution_journal import advance, export_report
from evoquant.market import mechanism_fixtures, parse_market
from evoquant.report import encoded
from evoquant.studio2 import Studio2


def input_at(n):
    p, raw = mechanism_fixtures(180)["CN_A"]
    raw = b"\n".join(raw.splitlines()[: n + 1]) + b"\n"
    return p, raw


def market_at(n):
    p, raw = input_at(n)
    return parse_market(raw, p), Config(initial_cash="100000", fee_fixed=p.fixed_fee, fee_bps="0")


def test_append_restart_retry_and_canonical_receipt(tmp_path):
    db = tmp_path / "learning.sqlite"
    m, c = market_at(80)
    first = advance(db, m, c)
    assert first["completed_generations"] == 0 and first["remaining_sessions"] == 41
    first_path = export_report(tmp_path, first)
    assert export_report(tmp_path, advance(db, m, c)) == first_path
    partial = advance(db, market_at(100)[0], c)
    assert partial["remaining_sessions"] == 21
    assert partial["pending_sha256"] == first["pending_sha256"]
    mature = advance(db, market_at(121)[0], c)
    assert mature["resolved_this_call"] and mature["completed_generations"] == 1
    assert mature["journal"]["history"][0]["frozen"]["sha256"] == first["pending_sha256"]
    assert mature["folds"][0]["sessions_after_freeze_clock"] is False
    assert mature["pending_cutoff"] == mature["session"]
    path = export_report(tmp_path, mature)
    again = advance(db, market_at(121)[0], c)
    assert again["completed_generations"] == 1 and not again["resolved_this_call"]
    assert export_report(tmp_path, again) == path
    later = advance(db, market_at(162)[0], c)
    assert (
        later["completed_generations"] == 2
        and later["folds"][0]["evaluate_through"] < later["folds"][1]["evaluate_from"]
    )
    assert not later["automatic_deployment"]
    assert not first["replayed_state"] and again["replayed_state"]
    assert len(later["journal"]["history"]) == 2
    assert (
        later["journal"]["history"][1]["frozen"]["previous"] == later["journal"]["history"][0]["evaluation"]["sha256"]
    )


def test_reject_modified_prefix_plan_and_tamper(tmp_path):
    db = tmp_path / "learning.sqlite"
    m, c = market_at(80)
    first = advance(db, m, c)
    p, raw = input_at(121)
    lines = raw.decode().splitlines()
    parts = lines[3].split(",")
    parts[10] = "0"
    lines[3] = ",".join(parts)
    changed = parse_market(("\n".join(lines) + "\n").encode(), p)
    with pytest.raises(ValueError, match="prefix"):
        advance(db, changed, c)
    with pytest.raises(ValueError, match="plan"):
        advance(db, m, replace(c, slippage_bps="11"))
    with pytest.raises(ValueError, match="not enough"):
        advance(db, market_at(79)[0], c, train=80)
    with sqlite3.connect(db) as con:
        state = json.loads(con.execute("SELECT payload FROM evolution").fetchone()[0])
        state["pending"]["challenger"] = None if first["pending_challenger"] else {"bogus": True}
        con.execute("UPDATE evolution SET payload=?", (encoded(state),))
    with pytest.raises(ValueError, match="integrity"):
        advance(db, m, c)


def test_crash_before_commit_rolls_back(tmp_path, monkeypatch):
    from evoquant import evolution_journal as ej

    m, c = market_at(80)
    db = tmp_path / "j.sqlite"
    first = advance(db, m, c)
    original = ej._freeze

    def fail_second(*args, **kwargs):
        if args[3] > 80:
            raise RuntimeError("crash before new pending commit")
        return original(*args, **kwargs)

    monkeypatch.setattr(ej, "_freeze", fail_second)
    with pytest.raises(RuntimeError):
        advance(db, market_at(121)[0], c)
    monkeypatch.setattr(ej, "_freeze", original)
    same = advance(db, m, c)
    assert same["pending_sha256"] == first["pending_sha256"] and same["completed_generations"] == 0
    assert advance(db, market_at(121)[0], c)["completed_generations"] == 1


def test_desktop_update_action(tmp_path):
    b = Studio2(tmp_path / "work")
    p, raw = input_at(80)
    profile = tmp_path / "profile.json"
    profile.write_bytes(encoded(p.__dict__))
    csv = tmp_path / "market.csv"
    csv.write_bytes(raw)

    def run():
        values = {
            k: b._tools._register_selection("strategy-learning", k, path)["token"]
            for k, path in (("csv", csv), ("profile", profile))
        }
        return b.run_action("strategy-learning", values)

    first = run()
    assert first["ok"], first
    assert first["result"]["rows"][0]["剩余日线"] == 41
    csv.write_bytes(input_at(121)[1])
    second = run()
    assert second["ok"], second
    assert second["result"]["rows"][0]["已完成轮次"] == 1


def test_online_learning_persists_reimport(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root = tmp_path / "online"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}

    def run(c, n, request_id):
        p, raw = input_at(n)
        values = {}
        for k, name, data in (("csv", "market.csv", raw), ("profile", "profile.json", encoded(p.__dict__))):
            resp = c.post(
                f"/api/v1/upload/strategy-learning/{k}",
                headers={**auth, "Content-Type": "application/octet-stream", "x-filename": name},
                content=data,
            )
            assert resp.status_code == 200, resp.text
            values[k] = resp.json()["id"]
        resp = c.post(
            "/api/v1/jobs",
            headers=auth,
            json={"action": "strategy-learning", "request_id": request_id, "values": values},
        )
        assert resp.status_code == 200, resp.text
        job = wait_job(c, resp.json()["id"], auth)
        assert job["status"] == "succeeded", job
        return job["result"]

    with client(online.create_app(root)) as c:
        x = run(c, 80, "a" * 32)
        assert x["rows"][0]["已完成轮次"] == 0
    with client(online.create_app(root)) as c:
        y = run(c, 121, "b" * 32)
        assert y["rows"][0]["已完成轮次"] == 1
        z = run(c, 121, "c" * 32)
        assert z["rows"][0]["已完成轮次"] == 1
        assert y["receipt"]["artifact_sha256"] == z["receipt"]["artifact_sha256"]
        assert not y["receipt"]["verified_replay"] and z["receipt"]["verified_replay"]
