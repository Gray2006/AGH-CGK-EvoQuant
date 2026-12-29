import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from threading import Lock

import pytest

from evoquant import external_commitment, independent_validation
from evoquant.data import FIELDS, Snapshot, synthetic
from evoquant.engine import Config
from evoquant.external_commitment import (
    COMMITMENT_SCHEMA,
    RECEIPT_SCHEMA,
    create_commitment,
    evaluate_commitment,
    read_commitment,
    read_first_result,
    verify_commitment,
)
from evoquant.independent_validation import MANIFEST_SCHEMA, validation_report, write_demo
from evoquant.report import digest, encoded


def test_commitment_preflight_no_outcomes_and_single_persisted_receipt(tmp_path, monkeypatch):
    manifest = write_demo(tmp_path / "panel")
    db = tmp_path / "commit.sqlite"
    original_run = independent_validation.run
    count = 0

    def counted(*args, **kwargs):
        nonlocal count
        count += 1
        return original_run(*args, **kwargs)

    monkeypatch.setattr(independent_validation, "run", counted)
    c = create_commitment(db, manifest)
    key = c["commitment_sha256"]
    assert c["schema"] == COMMITMENT_SCHEMA
    assert c["outcomes_computed_by_commit"] is False
    assert c["external_preregistration_verified"] is False
    assert c["independence_verified"] is False
    assert count == 0
    assert c == read_commitment(db) == create_commitment(db, manifest)
    assert read_first_result(db, key) is None
    assert not verify_commitment(db, manifest, key)
    assert count == 0

    r = evaluate_commitment(db, manifest, key)
    assert r["schema"] == RECEIPT_SCHEMA
    assert r["commitment_sha256"] == key
    assert r["validation_sha256"] == digest(encoded(r["validation"]))
    assert r["record_order"] == 2 and r["external_preregistration_verified"] is False
    assert count == 3 * 2 * 3  # 3 episodes * 2 regimes * 2 hypotheses + baseline
    assert r == read_first_result(db, key) == evaluate_commitment(db, manifest, key)
    assert count == 18  # no second calculation
    assert verify_commitment(db, manifest, key)
    assert count == 36
    assert r["validation"] == validation_report(manifest)


def test_same_canonical_json_accepted_but_mutation_refused_without_simulation(tmp_path, monkeypatch):
    manifest = write_demo(tmp_path / "panel")
    orig = json.loads(manifest.read_bytes())
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest)
    manifest.write_text(json.dumps(orig, separators=(",", ":"), ensure_ascii=False))
    assert create_commitment(db, manifest) == c
    monkeypatch.setattr(independent_validation, "run", lambda *a, **k: pytest.fail("outcome before match"))
    for mutated in (
        {**orig, "training_cutoff": "2019-12-30"},
        {**orig, "episodes": list(reversed(orig["episodes"]))},
        {**orig, "hypotheses": orig["hypotheses"][:1]},
        {**orig, "config": {**orig["config"], "max_drawdown": "0.10"}},
    ):
        manifest.write_bytes(encoded(mutated))
        with pytest.raises(ValueError, match="another external commitment"):
            create_commitment(db, manifest)
        with pytest.raises(ValueError, match="mismatch"):
            evaluate_commitment(db, manifest, c["commitment_sha256"])
    manifest.write_bytes(encoded(orig))
    assert read_first_result(db, c["commitment_sha256"]) is None
    with pytest.raises(ValueError, match="mismatch"):
        evaluate_commitment(db, manifest, "0" * 64)


def test_tampered_data_even_after_first_result_refused_and_new_journal_required(tmp_path):
    manifest = write_demo(tmp_path / "panel")
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest)
    r = evaluate_commitment(db, manifest, c["commitment_sha256"])
    data = manifest.parent / "demo-0.csv"
    data.write_bytes(data.read_bytes().replace(b"100000,1", b"100001,1"))
    with pytest.raises(ValueError, match="digest mismatch"):
        evaluate_commitment(db, manifest, c["commitment_sha256"])
    orig = json.loads(manifest.read_bytes())
    orig["episodes"][0]["sha256"] = digest(data.read_bytes())
    manifest.write_bytes(encoded(orig))
    with pytest.raises(ValueError, match="mismatch"):
        evaluate_commitment(db, manifest, c["commitment_sha256"])
    assert read_first_result(db, c["commitment_sha256"]) == r
    second = create_commitment(tmp_path / "separate.sqlite", manifest)
    assert second["commitment_sha256"] != c["commitment_sha256"]
    assert second["classification"] == "local_commitment_not_external_preregistration"


def test_invalid_preflight_cannot_initialize_journal(tmp_path):
    manifest = write_demo(tmp_path / "panel")
    m = json.loads(manifest.read_bytes())
    m["config"]["fee_bps"] = "900"  # invalid double cost; reject before any outcomes
    manifest.write_bytes(encoded(m))
    db = tmp_path / "failed.sqlite"
    with pytest.raises(ValueError):
        create_commitment(db, manifest)
    assert not db.exists()


def test_rollback_failed_calculation_and_concurrent_idempotent_first_result(tmp_path, monkeypatch):
    manifest = write_demo(tmp_path / "panel")
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest)
    key = c["commitment_sha256"]
    original = external_commitment.validation_report_prepared

    def failure(_):
        raise RuntimeError("artificial failure during outcomes")

    monkeypatch.setattr(external_commitment, "validation_report_prepared", failure)
    with pytest.raises(RuntimeError, match="artificial"):
        evaluate_commitment(db, manifest, key)
    assert read_first_result(db, key) is None
    n = 0
    lock = Lock()

    def counted(prepared):
        nonlocal n
        with lock:
            n += 1
        return original(prepared)

    monkeypatch.setattr(external_commitment, "validation_report_prepared", counted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: evaluate_commitment(db, manifest, key), range(2)))
    assert a == b
    assert n == 1
    assert read_first_result(db, key) == a


@pytest.mark.parametrize("corrupt", ["delete_result", "result_body", "commit_body", "marker"])
def test_tampered_journal_detected_without_replacement(tmp_path, corrupt):
    manifest = write_demo(tmp_path / "panel")
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest)
    key = c["commitment_sha256"]
    r = evaluate_commitment(db, manifest, key)
    with sqlite3.connect(db) as conn:
        if corrupt == "delete_result":
            conn.execute("DELETE FROM external_first_result")
        elif corrupt == "result_body":
            conn.execute("UPDATE external_first_result SET body=?", (encoded({**r, "record_order": 3}),))
        elif corrupt == "commit_body":
            conn.execute("UPDATE external_commitment SET body=?", (encoded({**c, "record_order": 3}),))
        else:
            conn.execute("UPDATE external_commitment SET first_result_sha256='wrong'")
    assert not verify_commitment(db, manifest, key)
    with pytest.raises(ValueError):
        evaluate_commitment(db, manifest, key)


def test_market_profile_hashes_bound(tmp_path):
    from evoquant.market import mechanism_fixtures

    manifest = write_demo(tmp_path / "panel")
    m = json.loads(manifest.read_bytes())
    m["episodes"] = []
    # Two distinct shaped market snapshots (different fixture lengths).
    fixtures = [
        mechanism_fixtures(80)["US_EQUITY"],
        mechanism_fixtures(90)["CN_A"],
    ]
    for j, (profile, raw) in enumerate(fixtures):
        csv = manifest.parent / f"data-{j}.csv"
        csv.write_bytes(raw)
        profile_path = manifest.parent / f"profile-{j}.json"
        profile_path.write_bytes(encoded(asdict(profile)))
        m["episodes"].append(
            {
                "id": f"market_{j}",
                "csv": csv.name,
                "sha256": digest(raw),
                "profile": profile_path.name,
                "profile_sha256": digest(profile_path.read_bytes()),
            }
        )
    m["training_cutoff"] = "2018-12-31"
    manifest.write_bytes(encoded(m))
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest)
    key = c["commitment_sha256"]
    assert all(v["profile_file_sha256"] and v["market_profile_sha256"] for v in c["verified_inputs"])
    r = evaluate_commitment(db, manifest, key)
    assert verify_commitment(db, manifest, key) and r["validation"] == validation_report(manifest)
    profile_path = manifest.parent / "profile-0.json"
    changed = json.loads(profile_path.read_bytes())
    changed["rule_source"] = "altered declaration"
    profile_path.write_bytes(encoded(changed))
    assert not verify_commitment(db, manifest, key)


def test_refuse_unrelated_database_and_existing_inputs(tmp_path):
    manifest = write_demo(tmp_path / "panel")
    db = tmp_path / "unrelated.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE unrelated(n)")
    with pytest.raises(ValueError, match="not a dedicated"):
        create_commitment(db, manifest)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("unrelated",)]
    with pytest.raises(ValueError, match="cannot overwrite"):
        create_commitment(manifest, manifest)
    with pytest.raises(ValueError, match="cannot overwrite"):
        create_commitment(manifest.parent / "demo-0.csv", manifest)


def test_real_optional_cgk_sealed_training_commitment(tmp_path):
    pytest.importorskip("agh_cgk")
    from evoquant.factor_exploration import exploration_catalog, explore

    previous = synthetic()
    bars = tuple(
        replace(b, open=Decimal(100) + Decimal(i) / 100, close=Decimal(100) + Decimal(i + 1) / 100)
        for i, b in enumerate(previous.bars)
    )
    snap = Snapshot(bars, digest(b"synthetic monotone training only fixture"), b"")
    cfg = Config(fee_fixed="0", fee_bps="0", slippage_bps="0")
    train_db = tmp_path / "training.sqlite"
    catalog = exploration_catalog()
    explore(snap, catalog, train_db, cfg, budget=16, seal=True)
    trained = explore(snap, catalog, train_db, cfg, budget=0, audit=True)
    sealed = trained["sealed"]
    assert sealed["review_hypothesis"] is not None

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
        "schema": MANIFEST_SCHEMA,
        "training_cutoff": sealed["training_cutoff"],
        "independence": {"mode": "descriptive", "basis": "Artificial training fixture only."},
        "hypotheses": [sealed["review_hypothesis"]],
        "episodes": episodes,
        "config": asdict(cfg),
    }
    manifest = tmp_path / "external.json"
    manifest.write_bytes(encoded(m))
    db = tmp_path / "commit.sqlite"
    c = create_commitment(db, manifest, sealed_training=trained)
    assert c["sealed_training"]["training_receipt_sha256"] == sealed["training_receipt_sha256"]
    assert c["sealed_training"]["training_journal_authenticated_here"] is False
    key = c["commitment_sha256"]
    with pytest.raises(ValueError):
        evaluate_commitment(db, manifest, key)
    changed = deepcopy(trained)
    changed["sealed"]["training_receipt_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="receipt or identity"):
        evaluate_commitment(db, manifest, key, sealed_training=changed)
    m["config"]["initial_cash"] = "20000"
    manifest.write_bytes(encoded(m))
    with pytest.raises(ValueError, match="risk and cost"):
        evaluate_commitment(db, manifest, key, sealed_training=trained)
    m["config"]["initial_cash"] = cfg.initial_cash
    manifest.write_bytes(encoded(m))
    r = evaluate_commitment(db, manifest, key, sealed_training=trained)
    assert r["validation"]["statistical_status"] == "descriptive_only"
    assert verify_commitment(db, manifest, key, sealed_training=trained)
