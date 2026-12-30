import json
import sqlite3

import pytest
from test_market_audit_ui import _files
from test_online import client, wait_job

from evoquant import online
from evoquant.market_audit_ui import SNAPSHOT

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def _build(tmp_path):
    root = tmp_path / "host"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    files = _files(tmp_path, SNAPSHOT)
    with client(online.create_app(root)) as c:
        values = {}
        for k, p in files.items():
            v = c.post(
                f"/api/v1/upload/{SNAPSHOT}/{k}",
                headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                content=p.read_bytes(),
            )
            assert v.status_code == 200
            values[k] = v.json()["id"]
        x = c.post("/api/v1/jobs", headers=auth, json={"request_id": "a" * 32, "action": SNAPSHOT, "values": values})
        ident = x.json()["id"]
        j = wait_job(c, ident, auth)
        assert j["status"] == "succeeded", j
        assert j["resume_attempts"] == 0 and not j["resume_available"]
        artifact = c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).content
        path = root / "research" / "studio2-managed" / f"{SNAPSHOT}-{ident}.json"
        assert path.read_bytes() == artifact
    return root, auth, ident, path, artifact, values


def _interrupt(root, ident):
    # Model process loss in the narrow gap between atomic artifact publication
    # and durable parent acknowledgement. Preserve actual worker output.
    with sqlite3.connect(root / "online.sqlite") as db:
        db.execute("UPDATE jobs SET status='running',result=NULL,artifact=NULL WHERE id=?", (ident,))


def test_restart_same_job_and_exact_artifact_reused(tmp_path):
    root, auth, ident, path, raw, _ = _build(tmp_path)
    _interrupt(root, ident)
    with client(online.create_app(root)) as c:
        before = c.get(f"/api/v1/jobs/{ident}", headers=auth).json()
        assert before["status"] == "interrupted" and before["resume_available"]
        assert c.post(f"/api/v1/jobs/{ident}/resume").status_code == 401
        assert (
            c.post(f"/api/v1/jobs/{ident}/resume", headers=auth, json={"replacement": "untrusted"}).status_code == 400
        )
        for _ in range(2):
            assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).json()["id"] == ident
        after = wait_job(c, ident, auth)
        assert after["status"] == "succeeded", after
        assert after["result"]["receipt"]["verified_replay"] and after["resume_attempts"] == 1
        assert not after["resume_available"]
        assert c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).content == raw
        assert list(path.parent.glob("*.json")) == [path]
        assert len(c.get("/api/v1/jobs", headers=auth).json()) == 1
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).json()["id"] == ident
        assert c.get(f"/api/v1/jobs/{ident}", headers=auth).json()["resume_attempts"] == 1


def test_tampered_prior_artifact_quarantined_not_overwritten(tmp_path):
    root, auth, ident, path, _, _ = _build(tmp_path)
    path.write_bytes(b"partial or tampered")
    _interrupt(root, ident)
    with client(online.create_app(root)) as c:
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).status_code == 200
        j = wait_job(c, ident, auth)
        assert j["status"] == "failed" and "differs" in j["error"]
        assert path.read_bytes() == b"partial or tampered" and not j["has_artifact"]
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).status_code == 400


def test_changed_upload_and_attempt_budget(tmp_path):
    root, auth, ident, path, raw, values = _build(tmp_path)
    _interrupt(root, ident)
    (root / "data" / values["scan_bars"] / "b.csv").write_bytes(b"tamper")
    with client(online.create_app(root)) as c:
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).status_code == 200
        j = wait_job(c, ident, auth)
        assert j["status"] == "failed" and "changed" in j["error"]
        assert path.read_bytes() == raw
    _interrupt(root, ident)
    with sqlite3.connect(root / "online.sqlite") as db:
        db.execute("UPDATE recoverable_jobs SET attempts=? WHERE job_id=?", (online.MAX_RESUMES, ident))
    with client(online.create_app(root)) as c:
        j = c.get(f"/api/v1/jobs/{ident}", headers=auth).json()
        assert j["status"] == "interrupted" and not j["resume_available"]
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).status_code == 400


def test_old_workspace_migration_does_not_authorize_mutating_or_unregistered_job(tmp_path):
    root = tmp_path / "host"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    ident = "b" * 32
    with sqlite3.connect(root / "online.sqlite") as db:
        db.execute("DROP TABLE recoverable_jobs")
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
            (ident, "c" * 32, json.dumps({"action": "learn", "values": {}}), "running", 1, 1, None, None, None),
        )
    with client(online.create_app(root)) as c:
        j = c.get(f"/api/v1/jobs/{ident}", headers=auth).json()
        assert j["status"] == "interrupted" and not j["resume_available"]
        assert j["resume_attempts"] is None
        assert c.post(f"/api/v1/jobs/{ident}/resume", headers=auth).status_code == 400
