import hashlib
import json

import pytest
from test_intraday_snapshot import fixture as snapshot_fixture
from test_market_scan import fixture as history_fixture
from test_market_scan import raw
from test_online import client, wait_job

from evoquant import intraday_snapshot as intraday
from evoquant import market_scan as ms
from evoquant import online
from evoquant.market_audit_ui import HISTORICAL, SNAPSHOT, STAGES, file_limit
from evoquant.studio2 import Studio2
from evoquant.studio2_tools import ACTIONS


def _files(tmp_path, action):
    p = tmp_path / action
    p.mkdir()
    if action == HISTORICAL:
        cfg, r, b = history_fixture(n=45, count=20, kind="sample")
    else:
        cfg, roster, quotes = snapshot_fixture(kind="synthetic")
        r = raw(ms.ROSTER, roster)
        b = raw(intraday.BAR, quotes)
    files = {"scan_manifest": p / "m.json", "scan_roster": p / "r.csv", "scan_bars": p / "b.csv"}
    files["scan_manifest"].write_text(json.dumps(cfg))
    files["scan_roster"].write_bytes(r)
    files["scan_bars"].write_bytes(b)
    return files


def _desktop(b, action, files, extra=None):
    values = {k: b._tools._register_selection(action, k, p)["token"] for k, p in files.items()}
    return b.run_action(action, {**values, **(extra or {})})


def test_desktop_five_modes_and_no_generic_commands(tmp_path):
    p = Studio2(tmp_path / "work")
    files = _files(tmp_path, HISTORICAL)
    assert ACTIONS[HISTORICAL].tool == "portfolio" and ACTIONS[SNAPSHOT].tool == "data"
    assert next(k for k, v in ACTIONS.items() if v.tool == "portfolio" and not v.advanced) == "portfolio"
    expected = [
        "evoquant.market-ranking-audit/1",
        "evoquant.ranked-cohort-replay/1",
        "evoquant.net-return-policy/1",
        "evoquant.persistent-portfolio/1",
        "evoquant.sector-effect-audit/1",
    ]
    for stage, schema in zip(STAGES, expected, strict=True):
        x = _desktop(p, HISTORICAL, files, {"stage": stage})
        assert x["ok"], x
        report = x["result"]["data"]
        assert report["report"]["schema"] == schema
        assert report["report"]["session"] and report["report"]["as_of"]
        assert x["result"]["rows"] and x["result"]["columns"]
        artifact = tmp_path / "work" / "studio2-managed" / report["path"]
        before = artifact.read_bytes()
        assert json.loads(before)["schema"] == schema
        again = _desktop(p, HISTORICAL, {**files, "scan_report": artifact}, {"stage": stage})
        assert again["ok"], again
        assert again["result"]["data"]["verified"] is True
        assert artifact.read_bytes() == before
    assert not _desktop(p, HISTORICAL, files, {"stage": "arbitrary"})["ok"]
    assert not _desktop(p, HISTORICAL, files, {"command": "shell"})["ok"]


def test_snapshot_stale_and_wrong_schema_desktop(tmp_path):
    b = Studio2(tmp_path / "work")
    files = _files(tmp_path, SNAPSHOT)
    x = _desktop(b, SNAPSHOT, files)
    assert x["ok"], x
    report = x["result"]["data"]["report"]
    assert report["state"] == "stale_or_incomplete" and not report["finalized_daily_research_eligible"]
    assert x["result"]["rows"][0]["可用上涨数"] is None
    assert x["result"]["columns"][:3] == ["范围", "状态", "覆盖"]
    assert not _desktop(b, HISTORICAL, files, {"stage": STAGES[0]})["ok"]
    assert file_limit(SNAPSHOT, "scan_bars") == 4 << 20 and file_limit(HISTORICAL, "scan_bars") == 160 << 20


def test_online_shared_contract_exact_hash_and_auth(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root = tmp_path / "host"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    desktop = Studio2(tmp_path / "work")
    with client(online.create_app(root)) as c:
        catalog = c.get("/api/v1/catalog", headers=auth).json()["actions"]
        assert HISTORICAL in catalog and SNAPSHOT in catalog
        for i, action in enumerate((HISTORICAL, SNAPSHOT)):
            files = _files(tmp_path, action)
            extra = {"stage": STAGES[3]} if action == HISTORICAL else {}
            d = _desktop(desktop, action, files, extra)
            assert d["ok"], d
            artifact = tmp_path / "work" / "studio2-managed" / d["result"]["data"]["path"]
            values = {}
            for k, p in files.items():
                resp = c.post(
                    f"/api/v1/upload/{action}/{k}",
                    headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                    content=p.read_bytes(),
                )
                assert resp.status_code == 200, resp.text
                values[k] = resp.json()["id"]
            request = {"request_id": str(i + 1) * 32, "action": action, "values": {**values, **extra}}
            resp = c.post("/api/v1/jobs", headers=auth, json=request)
            assert resp.status_code == 200, resp.text
            ident = resp.json()["id"]
            job = wait_job(c, ident, auth)
            assert job["status"] == "succeeded", job
            assert job["result"]["rows"] and not job["result"]["receipt"]["live_market_prediction"]
            assert job["result"]["receipt"]["data_as_of_timestamp"].endswith("Z")
            assert job["result"]["columns"][0] == ("成本倍数" if action == HISTORICAL else "范围")
            assert c.get(f"/api/v1/jobs/{ident}/artifact").status_code == 401
            report = c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth)
            assert report.status_code == 200 and report.content == artifact.read_bytes()
            assert hashlib.sha256(report.content).hexdigest() == job["result"]["receipt"]["artifact_sha256"]
            assert c.post("/api/v1/jobs", headers=auth, json=request).json()["id"] == ident


def test_online_sector_ablation_matches_desktop_and_unknown_not_promoted(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    root = tmp_path / "host"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    files = _files(tmp_path, HISTORICAL)
    stage = {"stage": STAGES[4]}
    desktop = Studio2(tmp_path / "work")
    d = _desktop(desktop, HISTORICAL, files, stage)
    assert d["ok"] and all(row["自动晋级"] == "否" for row in d["result"]["rows"])
    artifact = tmp_path / "work" / "studio2-managed" / d["result"]["data"]["path"]
    with client(online.create_app(root)) as c:
        values = {}
        for key, p in files.items():
            response = c.post(
                f"/api/v1/upload/{HISTORICAL}/{key}",
                headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                content=p.read_bytes(),
            )
            assert response.status_code == 200, response.text
            values[key] = response.json()["id"]
        request = {"request_id": "a" * 32, "action": HISTORICAL, "values": {**values, **stage}}
        response = c.post("/api/v1/jobs", headers=auth, json=request)
        assert response.status_code == 200, response.text
        ident = response.json()["id"]
        job = wait_job(c, ident, auth)
        assert job["status"] == "succeeded", job
        result = job["result"]
        assert result["rows"] and all(
            row["描述性结果"] == "证据不足" and row["自动晋级"] == "否" for row in result["rows"]
        )
        assert not result["receipt"]["live_market_prediction"]
        assert c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).content == artifact.read_bytes()
