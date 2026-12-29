import sqlite3
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal

import pytest

from evoquant.data import FIELDS, Snapshot, synthetic
from evoquant.engine import Config
from evoquant.factor_exploration import exploration_catalog, explore, review
from evoquant.report import digest, encoded

pytest.importorskip("agh_cgk")


def test_budget_resume_exact_cgk_order_and_audit(tmp_path):
    snap = synthetic()
    cat = exploration_catalog()
    db = tmp_path / "explore.sqlite"
    first = explore(snap, cat, db, source="synthetic", budget=4)
    assert first["new_probes"] == 4 and first["new_training_backtests"] == 8
    assert first["remaining_candidates"] == 11 and not first["holdout_accessed"]
    assert all(r["reason"] == "endpoint" for r in first["probes"])
    second = explore(snap, cat, db, source="synthetic", budget=3)
    assert second["probes"][:4] == first["probes"] and second["new_probes"] == 3
    assert any(r["reason"] in {"boundary", "coverage"} for r in second["probes"])
    r = explore(snap, cat, db, source="synthetic", budget=0, audit=True)
    assert r["new_probes"] == 0 and r["independent_audit_backtests"] == 14
    assert r["probes"] == second["probes"]
    full = explore(snap, cat, db, source="synthetic", budget=16)
    assert full["remaining_candidates"] == 0 and full["new_probes"] == 8
    direct = explore(snap, cat, tmp_path / "direct.sqlite", source="synthetic", budget=16)
    assert full["probes"] == direct["probes"]
    assert full["training_receipt_sha256"] == direct["training_receipt_sha256"]


def test_seal_immutability_and_reject_tampering(tmp_path):
    snap = synthetic()
    cat = exploration_catalog()
    db = tmp_path / "journal.sqlite"
    r = explore(snap, cat, db, source="synthetic", budget=3, seal=True)
    assert r["sealed"]["measured_candidates"] == 3 and r["sealed"]["selection"] is None
    again = explore(snap, cat, db, source="synthetic", budget=16)
    assert again["new_probes"] == 0 and again["sealed"] == r["sealed"]
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE eq_explore_probes SET receipt='tampered' WHERE seq=1")
    with pytest.raises(ValueError, match="chain"):
        explore(snap, cat, db, source="synthetic", budget=0, audit=True)


def test_refuse_new_training_config_or_catalog(tmp_path):
    snap = synthetic()
    cat = exploration_catalog()
    db = tmp_path / "journal.sqlite"
    explore(snap, cat, db, source="synthetic", budget=2)
    with pytest.raises(ValueError, match="bound"):
        explore(snap, cat, db, Config(initial_cash="20000"), source="synthetic", budget=1)
    altered = exploration_catalog()
    altered["families"][0]["grid"]["parameters"]["p_period"] = [3, 5, 8, 12, 16]
    with pytest.raises(ValueError, match="bound"):
        explore(snap, altered, db, source="synthetic", budget=1)
    with pytest.raises(ValueError):
        explore(snap, cat, tmp_path / "missing.sqlite", source="synthetic", budget=0)


def monotone():
    snap = synthetic()
    bars = tuple(
        replace(b, open=Decimal(100) + Decimal(i) / 100, close=Decimal(100) + Decimal(i + 1) / 100)
        for i, b in enumerate(snap.bars)
    )
    return Snapshot(bars, digest(b"monotone training only fixture"), b"")


def test_measured_neighbours_and_independent_review(tmp_path):
    snap = monotone()
    cat = exploration_catalog()
    cfg = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    db = tmp_path / "training.sqlite"
    r = explore(snap, cat, db, cfg, budget=16, seal=True)
    sealed = r["sealed"]
    assert sealed["search_complete"] and sealed["selection"] is not None
    assert len(sealed["selection"]["measured_neighbours"]) == 3
    episodes = []
    for j in range(2):
        price = Decimal(100 + j)
        rows = [",".join(FIELDS)]
        for i in range(45):
            day = snap.bars[-1].day + timedelta(days=1 + j * 50 + i)
            close = price + Decimal(j + 1) / 100
            rows.append(f"{day},{price},{close},100000,1")
            price = close
        raw = ("\n".join(rows) + "\n").encode()
        p = tmp_path / f"review-{j}.csv"
        p.write_bytes(raw)
        episodes.append({"id": f"review_{j}", "csv": p.name, "sha256": digest(raw)})
    m = {
        "schema": "evoquant.external-validation-input/1",
        "training_cutoff": sealed["training_cutoff"],
        "independence": {"mode": "descriptive", "basis": "Artificial mechanism fixture"},
        "hypotheses": [sealed["review_hypothesis"]],
        "episodes": episodes,
        "config": asdict(cfg),
    }
    path = tmp_path / "manifest.json"
    path.write_bytes(encoded(m))
    report = review(snap, cat, db, path, cfg)
    assert report["sealed_training"] == sealed and not report["holdout_ingested_by_cgk"]
    assert report["validation"]["statistical_status"] == "descriptive_only"
    assert explore(snap, cat, db, cfg, budget=0)["sealed"] == sealed
    m["config"]["initial_cash"] = "20000"
    path.write_bytes(encoded(m))
    with pytest.raises(ValueError, match="configuration"):
        review(snap, cat, db, path, cfg)


def test_cli_exploration_resume(tmp_path):
    from evoquant.cli import main

    path = tmp_path / "cat.json"
    path.write_bytes(encoded(exploration_catalog()))
    args = ["factor-explore", "--catalog", str(path), "--db", str(tmp_path / "journal.sqlite")]
    assert main([*args, "--budget", "2"]) == 0
    assert main([*args, "--budget", "0", "--audit"]) == 0
    assert main([*args, "--budget", "0", "--seal"]) == 0


def test_desktop_freezes_training_and_external_review(tmp_path):
    from evoquant.desktop_service import (
        exploration_review,
        explore_family,
        reopen_exploration,
        reopen_exploration_review,
    )

    train = tmp_path / "train.csv"
    s = monotone()
    train.write_bytes(
        (
            ",".join(FIELDS) + "\n" + "\n".join(f"{b.day},{b.open},{b.close},{b.volume},1" for b in s.bars) + "\n"
        ).encode()
    )
    cfg = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    ws = tmp_path / "workspace"
    cat = encoded(exploration_catalog()).decode()
    first = explore_family(ws, train, None, cat, cfg, budget=4)
    assert first["report"]["new_probes"] == 4
    last = explore_family(ws, train, None, cat, cfg, budget=16, seal=True)
    assert first["path"] == last["path"] and last["verified"]
    sealed = last["report"]["sealed"]
    assert sealed["review_hypothesis"] is not None
    train.write_text("changed")
    assert reopen_exploration(last["path"])["report"]["sealed"] == sealed
    episodes = []
    for j in range(2):
        price = Decimal(100 + j)
        rows = [",".join(FIELDS)]
        for i in range(40):
            day = s.bars[-1].day + timedelta(days=1 + j * 45 + i)
            close = price + Decimal(j + 1) / 100
            rows.append(f"{day},{price},{close},100000,1")
            price = close
        raw = ("\n".join(rows) + "\n").encode()
        p = tmp_path / f"external-{j}.csv"
        p.write_bytes(raw)
        episodes.append({"id": f"external_{j}", "csv": p.name, "sha256": digest(raw)})
    m = {
        "schema": "evoquant.external-validation-input/1",
        "training_cutoff": sealed["training_cutoff"],
        "independence": {"mode": "descriptive", "basis": "Artificial mechanism fixture"},
        "hypotheses": [sealed["review_hypothesis"]],
        "episodes": episodes,
        "config": asdict(cfg),
    }
    path = tmp_path / "review.json"
    path.write_bytes(encoded(m))
    review_result = exploration_review(ws, last["path"], path)
    assert review_result["verified"] and reopen_exploration_review(review_result["path"]) == review_result
    path.write_text("changed")
    assert reopen_exploration_review(review_result["path"]) == review_result


def test_concurrent_budget_commits_unique_probes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    snap = synthetic()
    cat = exploration_catalog()
    db = tmp_path / "explore.sqlite"

    def worker():
        return explore(snap, cat, db, source="synthetic", budget=4)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [f.result() for f in [pool.submit(worker), pool.submit(worker)]]
    assert a["new_probes"] == b["new_probes"] == 4
    result = explore(snap, cat, db, source="synthetic", budget=0, audit=True)
    assert len(result["probes"]) == 8
    assert len({r["candidate"] for r in result["probes"]}) == 8
