import hashlib
import io
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from evoquant import online
from evoquant.data import synthetic
from evoquant.desktop_service import reopen
from evoquant.online_quotes import CHINA, classify, parse_minute


def wait_job(client, ident, headers=None):
    for _ in range(250):
        value = client.get(f"/api/v1/jobs/{ident}", headers=headers).json()
        if value["status"] not in {"queued", "running"}:
            return value
        time.sleep(0.04)
    pytest.fail("job did not finish in ten seconds")


@pytest.fixture
def owner(tmp_path):
    root = tmp_path / "gateway"
    online.initialize(root)
    token = (root / "owner.token").read_text(encoding="ascii").strip()
    return root, {"Authorization": "Bearer " + token}


def client(app):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    return TestClient(app)


def test_workspace_lock_and_interrupted_receipt(owner):
    root, _ = owner
    service = online.Online(root)
    try:
        with pytest.raises(ValueError, match="in use"):
            online.Online(root)
    finally:
        service.close()
    with sqlite3.connect(root / "online.sqlite") as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "b" * 32,
                "c" * 32,
                online.encoded({"action": "preview", "values": {}}).decode(),
                "running",
                1,
                1,
                None,
                None,
                None,
            ),
        )
    service = online.Online(root)
    try:
        assert service.job("b" * 32)["status"] == "interrupted"
        assert service.submit("c" * 32, "preview", {}) == "b" * 32
        assert service.job("b" * 32)["status"] == "interrupted"
    finally:
        service.close()
    lock = online._exclusive_lock(root / "worker.lock")
    try:
        with pytest.raises(ValueError, match="in use"):
            online.Online(root)
    finally:
        lock.close()


def test_http_security_and_bounded_body(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root, auth = owner
    with client(online.create_app(root)) as c:
        page = c.get("/")
        assert page.status_code == 200 and "connect-src 'self'" in page.headers["Content-Security-Policy"]
        assert page.headers["Cache-Control"] == "no-store"
        assert c.get("/static/app.js").status_code == 200
        assert c.get("/static/style.css").status_code == 200
        assert c.get("/static/manifest.webmanifest").status_code == 200
        assert c.get("/static/icon-192.png").status_code == 200
        assert c.get("/static/owner.token").status_code == 404
        assert c.get("/api/v1/catalog").status_code == 401
        assert c.get("/api/v1/jobs", headers={"Authorization": "Bearer incorrect"}).status_code == 401
        spec = c.get("/api/v1/catalog", headers=auth).json()
        assert set(spec["actions"]) == online.ONLINE_ACTIONS
        assert "quote-poll" in spec["desktop_only_actions"] and not spec["quote_provider_enabled"]
        bad = {"request_id": "a" * 32, "action": "quote-poll", "values": {}}
        assert c.post("/api/v1/jobs", headers=auth, json=bad).status_code == 400
        assert c.post("/api/v1/jobs", headers=auth, content=b"x" * (online.MAX_REQUEST + 1)).status_code == 413
        dup = b'{"request_id":"a","request_id":"b","action":"preview","values":{}}'
        assert c.post("/api/v1/jobs", headers=auth, content=dup).status_code == 400
        assert c.get("/api/v1/jobs", headers=auth).json() == []
        assert c.get("/api/v1/quote/600172?refresh=true", headers=auth).json()["freshness"] == "unavailable"


def test_upload_role_path_and_artifact_verification(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root, auth = owner
    with client(online.create_app(root)) as c:
        headers = {**auth, "Content-Type": "application/octet-stream", "X-Filename": "data.csv"}
        r = c.post("/api/v1/upload/preview/csv", headers=headers, content=synthetic().raw)
        assert r.status_code == 200
        uid = r.json()["id"]
        payload = {"request_id": "a" * 32, "action": "backtest", "values": {"csv": uid}}
        assert c.post("/api/v1/jobs", headers=auth, json=payload).status_code == 400
        path = {**headers, "X-Filename": "..%2fowner.token"}
        assert c.post("/api/v1/upload/backtest/csv", headers=path, content=b"x").status_code == 400
        r = c.post("/api/v1/upload/backtest/csv", headers=headers, content=synthetic().raw)
        assert r.status_code == 200
        uid = r.json()["id"]
        payload["values"]["csv"] = uid
        response = c.post("/api/v1/jobs", headers=auth, json=payload)
        assert response.status_code == 200
        ident = response.json()["id"]
        assert c.post("/api/v1/jobs", headers=auth, json=payload).json()["id"] == ident
        payload["values"]["lookback"] = "5"
        assert c.post("/api/v1/jobs", headers=auth, json=payload).status_code == 400
        job = wait_job(c, ident, auth)
        assert job["status"] == "succeeded", job["error"]
        receipt = job["result"]["receipt"]
        assert receipt["verified_replay"] and receipt["data_as_of_session"] == str(synthetic().bars[-1].day)
        response = c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth)
        assert response.status_code == 200
        assert (
            hashlib.sha256(response.content).hexdigest()
            == receipt["artifact_sha256"]
            == response.headers["X-Artifact-SHA256"]
        )
        assert reopen(root / "research" / receipt["engine_report_id"])["verified"]
        assert len(c.get("/api/v1/jobs", headers=auth).json()) == 1
        assert "result" not in c.get("/api/v1/jobs", headers=auth).json()[0]
        (root / "research" / receipt["engine_report_id"] / "results.json").write_bytes(b"corrupt")
        assert c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).status_code == 400
        (root / "data" / uid / "data.csv").write_bytes(b"tamper")
        bad = c.post("/api/v1/jobs", headers=auth, json={**payload, "request_id": "d" * 32})
        assert bad.status_code == 200
        result = wait_job(c, bad.json()["id"], auth)
        assert result["status"] == "failed" and "changed" in result["error"]


def test_zip_validation(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root, auth = owner
    with client(online.create_app(root)) as c:
        headers = {**auth, "Content-Type": "application/octet-stream", "X-Filename": "data.zip", "X-Entry": "data.csv"}
        for names in (("../owner.token",), ("data.csv", "DATA.csv"), ("NUL.csv",)):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name in names:
                    z.writestr(name, b"x")
            assert c.post("/api/v1/upload/backtest/csv", headers=headers, content=buf.getvalue()).status_code == 400
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            info = zipfile.ZipInfo("data.csv")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "../owner.token")
        assert c.post("/api/v1/upload/backtest/csv", headers=headers, content=buf.getvalue()).status_code == 400
        assert list((root / "data").iterdir()) == []


def tick(symbol="600172", day="2026-12-30 10:15:00", close="7.55"):
    raw = (
        '=([{"day":"'
        + day
        + '","open":"7.55","high":"7.58","low":"7.52","close":"'
        + close
        + '","volume":"100","amount":"755"}]);'
    ).encode()
    return parse_minute(raw, symbol, int(datetime(2026, 12, 30, 10, 15, 30, tzinfo=CHINA).timestamp() * 1000))


def test_quote_stale_backoff_and_invalid_response(owner):
    root, _ = owner
    observation = tick()
    t = [observation["source_time_ms"] + 30000]
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        if len(calls) == 1:
            return observation
        return {**observation, "instrument": "000001", "source_time_ms": t[0] + 1}

    service = online.Online(root, enable_sina=True, minute_fetch=fetch, clock=lambda: t[0])
    try:
        assert service.quote("600172", refresh=False)["freshness"] == "unavailable"
        assert not calls
        result = service.quote("600172", refresh=True)
        assert result["freshness"] == "recent_minute" and result["observation"]["last"] == "7.55"
        assert not service.quote("000001", refresh=True)["refresh_performed"]
        t[0] += 200000
        assert service.quote("600172")["freshness"] == "stale"
        result = service.quote("600172", refresh=True)
        assert result["freshness"] == "stale" and result["observation"] == observation
        assert result["provider_error"] == "invalid_or_unavailable_response"
        assert len(calls) == 2
        assert not service.quote("000001", refresh=True)["refresh_performed"]
        assert classify(observation, observation["source_time_ms"] - 1) == "clock_skew"
    finally:
        service.close()


def test_real_http_disconnect_reconnect_and_report_identity(owner, tmp_path):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    root, auth = owner
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).parent.parent / "src") + os.pathsep + env.get("PYTHONPATH", "")
    with (tmp_path / "server.log").open("wb") as log:
        p = subprocess.Popen(
            [sys.executable, "-m", "evoquant", "online-serve", "--workspace", str(root), "--port", str(port)],
            env=env,
            stdout=log,
            stderr=log,
        )
        try:
            with httpx.Client(base_url=base, headers=auth, timeout=5, trust_env=False) as phone:
                for _ in range(100):
                    try:
                        if phone.get("/api/v1/catalog").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                else:
                    pytest.fail("server did not start")
                payload = {"request_id": "e" * 32, "action": "backtest", "values": {}}
                ident = phone.post("/api/v1/jobs", json=payload).json()["id"]
            # Original phone connection is now closed; the service owns the job.
            with httpx.Client(base_url=base, headers=auth, timeout=5, trust_env=False) as desktop:
                job = wait_job(desktop, ident)
                assert job["status"] == "succeeded", job["error"]
                receipt = job["result"]["receipt"]
                assert receipt["verified_replay"] and receipt["data_as_of_session"] == str(synthetic().bars[-1].day)
                assert desktop.post("/api/v1/jobs", json=payload).json()["id"] == ident
                report = desktop.get(f"/api/v1/jobs/{ident}/artifact").content
                assert hashlib.sha256(report).hexdigest() == receipt["artifact_sha256"]
                actual = reopen(root / "research" / receipt["engine_report_id"])
                assert actual["verified"] and json.loads(report) == actual["results"]
                assert len(desktop.get("/api/v1/jobs").json()) == 1
            with httpx.Client(base_url=base, headers=auth, timeout=5, trust_env=False) as phone:
                assert phone.get(f"/api/v1/jobs/{ident}").json()["result"]["receipt"] == receipt
                assert len(phone.get("/api/v1/jobs").json()) == 1
        finally:
            p.terminate()
            p.wait(timeout=15)


def test_shared_decision_study_job(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root, auth = owner
    with client(online.create_app(root)) as c:
        ident = c.post(
            "/api/v1/jobs", headers=auth, json={"request_id": "f" * 32, "action": "decision-study", "values": {}}
        ).json()["id"]
        job = wait_job(c, ident, auth)
        assert job["status"] == "succeeded", job["error"]
        receipt = job["result"]["receipt"]
        assert receipt["verified_replay"] and receipt["engine_report_id"].startswith("decision-")
        assert receipt["data_as_of_session"] and job["result"]["rows"]
        assert receipt["engine_report_id"] in c.get("/api/v1/catalog", headers=auth).json()["runs"]
        again = c.post(
            "/api/v1/jobs",
            headers=auth,
            json={"request_id": "1" * 32, "action": "replay", "values": {"run": receipt["engine_report_id"]}},
        ).json()["id"]
        checked = wait_job(c, again, auth)
        assert checked["status"] == "succeeded" and checked["result"]["receipt"] == receipt


def test_shared_cgk_learning_job(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("agh_cgk")
    root, auth = owner
    with client(online.create_app(root)) as c:
        ident = c.post(
            "/api/v1/jobs", headers=auth, json={"request_id": "2" * 32, "action": "decision-study", "values": {}}
        ).json()["id"]
        job = wait_job(c, ident, auth)
        assert job["status"] == "succeeded", job["error"]
        report = job["result"]["receipt"]["engine_report_id"]
        for request_id, budget in (("3" * 32, "2"), ("4" * 32, "0")):
            ident = c.post(
                "/api/v1/jobs",
                headers=auth,
                json={
                    "request_id": request_id,
                    "action": "decision-learn",
                    "values": {"run": report, "budget": budget},
                },
            ).json()["id"]
            job = wait_job(c, ident, auth)
            assert job["status"] == "succeeded", job["error"]
            assert job["result"]["data"]["new_training_receipts"] == int(budget)
            assert not job["result"]["data"]["holdout_ingested"]
            assert job["result"]["receipt"]["engine_report_id"] == report
            assert not job["has_artifact"]


def test_portfolio_uploaded_bundle_and_manifest_containment(owner, tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from evoquant.portfolio import write_demo

    root, auth = owner
    fixture = tmp_path / "portfolio-fixture"
    manifest = write_demo(fixture)
    headers = {
        **auth,
        "Content-Type": "application/octet-stream",
        "X-Filename": "portfolio.zip",
        "X-Entry": manifest.name,
    }

    def bundle(unsafe=False):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as z:
            for path in fixture.iterdir():
                if path == manifest and unsafe:
                    obj = json.loads(path.read_bytes())
                    obj["assets"][0]["csv"] = "../../owner.token"
                    z.writestr(path.name, json.dumps(obj))
                else:
                    z.write(path, path.name)
        return raw.getvalue()

    with client(online.create_app(root)) as c:
        for suffix, unsafe in (("5", True), ("6", False)):
            r = c.post("/api/v1/upload/portfolio/manifest", headers=headers, content=bundle(unsafe))
            assert r.status_code == 200
            j = c.post(
                "/api/v1/jobs",
                headers=auth,
                json={"request_id": suffix * 32, "action": "portfolio", "values": {"manifest": r.json()["id"]}},
            )
            result = wait_job(c, j.json()["id"], auth)
            if unsafe:
                assert result["status"] == "failed" and not result["has_artifact"]
            else:
                assert result["status"] == "succeeded", result["error"]
                assert result["result"]["receipt"]["verified_replay"] and result["has_artifact"]


def test_cached_quote_watchlist_is_bounded_consistent_and_never_fetches(owner):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root, auth = owner
    observation = tick()
    t = [observation["source_time_ms"] + 30000]
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        return {**observation, "instrument":symbol}

    with client(online.create_app(root, enable_sina=True, minute_fetch=fetch, clock=lambda:t[0])) as c:
        assert c.get("/api/v1/quote-watchlist?symbols=600172").status_code == 401
        assert c.get("/api/v1/quote/600172?refresh=true", headers=auth).status_code == 200
        individual = c.get("/api/v1/quote/600172", headers=auth).json()
        watch = c.get("/api/v1/quote-watchlist?symbols=000001,600172", headers=auth).json()
        assert watch["requested"] == 2 and watch["network_calls"] == 0
        assert not watch["full_market_live"] and watch["not_tick_realtime"]
        assert watch["freshness_counts"] == {"unavailable":1,"recent_minute":1}
        assert watch["results"][1] == individual and watch["results"][0]["observation"] is None
        assert calls == ["600172"]
        for invalid in ("600172,600172", "600172,../etc", "", ",".join(f"60{i:04d}" for i in range(201))):
            assert c.get("/api/v1/quote-watchlist", params={"symbols":invalid}, headers=auth).status_code == 400
        t[0] += 200000
        watch = c.get("/api/v1/quote-watchlist?symbols=600172", headers=auth).json()
        assert watch["freshness_counts"] == {"stale":1}
        assert calls == ["600172"]
