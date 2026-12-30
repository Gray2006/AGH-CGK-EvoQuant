import copy
import sqlite3
from contextlib import closing

import pytest
from test_archive_learning import files, fixture

from evoquant import evolution_feedback as feedback
from evoquant.archive_learning import convert
from evoquant.engine import Config
from evoquant.evolution_journal import _stamp, advance
from evoquant.report import digest
from evoquant.studio2 import Studio2


@pytest.fixture
def frozen(tmp_path):
    archive, profile, sessions = fixture(tmp_path, 61)
    market, receipt = convert(archive.path, sessions, sessions[-1] + "T09:00:00Z", profile)
    cfg = Config(fee_fixed=profile.fixed_fee, fee_bps="0")
    journal = tmp_path / "evolution.sqlite"
    result = advance(journal, market, cfg, train=60, test=22, gap=1, archive_receipt=receipt)
    return market, journal, result


def test_training_only_actual_cgk_resume_and_audit(tmp_path, frozen):
    pytest.importorskip("agh_cgk")
    market, journal, r = frozen
    db = tmp_path / "feedback.sqlite"
    original = digest(journal.read_bytes())
    with pytest.raises(ValueError, match="explicit permission"):
        feedback.learn_frozen_training(market, r["journal"], db, consent=False)
    assert not db.exists()
    first = feedback.learn_frozen_training(market, r["journal"], db, consent=True, budget=3)
    assert first["new_gate_receipts"] == 3 and not first["complete"]
    second = feedback.learn_frozen_training(market, r["journal"], db, consent=True, budget=128)
    expected = r["journal"]["pending"]["training"]["candidate_count"] * 6
    assert second["complete"] and second["new_gate_receipts"] == expected - 3
    assert second["model_calls"] == second["model_tokens"] == 0
    assert not second["heldout_results_ingested"] and not second["selection_modified"]
    assert digest(journal.read_bytes()) == original
    before = db.read_bytes()
    audited = feedback.learn_frozen_training(market, r["journal"], db, consent=True, budget=0)
    assert audited["complete"] and audited["new_gate_receipts"] == 0 and db.read_bytes() == before
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("select project,goal,sample,strategy,problem from attempts").fetchall()
        assert len(rows) == expected
        assert all(row[0].startswith("evoquant:evolution-gate:") and len(row[2]) == 64 for row in rows)
        facts = conn.execute("select value,source from facts").fetchall()
        assert facts == [
            (r["journal"]["pending"]["training"]["training_receipt_sha256"], "verified-local-frozen-training")
        ]
        assert conn.execute("PRAGMA application_id").fetchone()[0] == feedback.CONTRACT.application_id


def test_reject_rehashed_training_tamper_before_db_write(tmp_path, frozen):
    pytest.importorskip("agh_cgk")
    market, _, r = frozen
    journal = copy.deepcopy(r["journal"])
    pending = journal["pending"]
    pending["training"]["records"][0]["training_blocks"][0]["base"]["net_return"] = "8.5"
    journal["pending"] = _stamp({k: v for k, v in pending.items() if k != "sha256"})
    db = tmp_path / "feedback.sqlite"
    with pytest.raises(ValueError, match="does not reproduce"):
        feedback.learn_frozen_training(market, journal, db, consent=True)
    assert not db.exists()


def test_actual_desktop_feedback_opt_in(tmp_path):
    pytest.importorskip("agh_cgk")
    paths, dates = files(tmp_path)
    b = Studio2(tmp_path / "work")

    def run(mode, budget):
        tokens = {k: b._tools._register_selection("archive-strategy-learning", k, p)["token"] for k, p in paths.items()}
        return b.run_action(
            "archive-strategy-learning",
            {
                **tokens,
                "as_of": dates[-1] + "T09:00:00Z",
                "train": "60",
                "test": "22",
                "feedback_mode": mode,
                "feedback_budget": str(budget),
            },
        )

    closed = run("关闭", 3)
    assert closed["ok"] and not any(x.get("CGK 训练反馈") for x in closed["result"]["rows"])
    opened = run("授权本地训练门限", 3)
    assert opened["ok"], opened
    assert any(x.get("本次新增回执") == 3 and x.get("未传入验证数据") for x in opened["result"]["rows"])
    audit = run("授权本地训练门限", 0)
    assert audit["ok"] and any(x.get("回执数量") == 3 and x.get("本次新增回执") == 0 for x in audit["result"]["rows"])


def test_actual_online_feedback_permission_and_budget(tmp_path):
    pytest.importorskip("agh_cgk")
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from test_online import client, wait_job

    from evoquant import online

    paths, dates = files(tmp_path)
    root = tmp_path / "gateway"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    with client(online.create_app(root)) as c:
        values = {}
        for k, p in paths.items():
            resp = c.post(
                f"/api/v1/upload/archive-strategy-learning/{k}",
                headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                content=p.read_bytes(),
            )
            assert resp.status_code == 200
            values[k] = resp.json()["id"]

        def run(req, budget):
            response = c.post(
                "/api/v1/jobs",
                headers=auth,
                json={
                    "request_id": req * 32,
                    "action": "archive-strategy-learning",
                    "values": {
                        **values,
                        "as_of": dates[-1] + "T09:00:00Z",
                        "train": "60",
                        "test": "22",
                        "feedback_mode": "授权本地训练门限",
                        "feedback_budget": str(budget),
                    },
                },
            )
            assert response.status_code == 200, response.text
            job = wait_job(c, response.json()["id"], auth)
            assert job["status"] == "succeeded", job
            return job["result"]["rows"]

        first = run("a", 2)
        assert any(x.get("本次新增回执") == 2 and x.get("未传入验证数据") for x in first)
        second = run("b", 0)
        assert any(x.get("回执数量") == 2 and x.get("本次新增回执") == 0 for x in second)


def test_mature_archive_preserves_prior_training_scope(tmp_path):
    pytest.importorskip("agh_cgk")
    archive, profile, dates = fixture(tmp_path, 84)
    config = Config(fee_fixed=profile.fixed_fee, fee_bps="0")
    db = tmp_path / "evolution.sqlite"
    fb = tmp_path / "feedback.sqlite"
    first, capture = convert(archive.path, dates[:61], dates[60] + "T09:00:00Z", profile)
    old = advance(db, first, config, train=60, test=22, gap=1, archive_receipt=capture)
    a = feedback.learn_frozen_training(first, old["journal"], fb, consent=True, budget=3)
    original_feedback = fb.read_bytes()
    second, capture2 = convert(archive.path, dates, dates[-1] + "T09:00:00Z", profile)
    grown = advance(db, second, config, train=60, test=22, gap=1, archive_receipt=capture2)
    assert grown["completed_generations"] == 1
    audit = feedback.learn_frozen_training(second, grown["journal"], fb, consent=True, budget=0)
    assert len(audit["records"]) == 2 and audit["records"][0] == a["records"][0]
    assert audit["records"][1]["recorded_gate_receipts"] == 0
    assert fb.read_bytes() == original_feedback
