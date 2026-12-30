from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from evoquant import vps_batch as b
from evoquant import vps_bridge as bridge
from evoquant import vps_reliability as reliability
from evoquant.cli import main
from evoquant.desktop_service import reopen_vps_spot
from evoquant.report import digest, encoded


def fixture(tmp_path):
    p = tmp_path / "demo"
    bridge.demo(p)
    manifest = {
        "schema": b.MANIFEST_SCHEMA,
        "tasks": [
            {"id": "study", "kind": "spot", "history": "history.json", "plan": "plan.json"},
            {
                "id": "audit",
                "kind": "audit",
                "fills": "fills.json",
                "contracts": "contracts.json",
                "provenance": "provenance.json",
                "initial_equity": 100,
            },
        ],
    }
    m = p / "batch.json"
    m.write_bytes(encoded(manifest))
    return p, m, manifest


def never(*args, **kwargs):
    raise AssertionError("completed or invalid task must not be evaluated")


def test_v2_positive_but_underperforming_benchmark_and_legacy_verify(tmp_path):
    p, _, _ = fixture(tmp_path)
    legacy = bridge.spot_result(p / "history.json", p / "plan.json", schema=bridge.SPOT_LEGACY_SCHEMA)
    (p / "report.json").write_bytes(encoded(legacy))
    result = reopen_vps_spot(p)
    assert result["verified"] and result["report"] == legacy
    modern = bridge.spot_result(p / "history.json", p / "plan.json")
    assert modern["schema"] == bridge.SPOT_SCHEMA
    ref = modern["reference"]
    assert ref["schema"] == reliability.SCHEMA and ref["positive_all_stress_windows"]
    a = ref["assessment"]
    assert a["status"] == "local_axes_failed" and not a["stable_all_windows"]
    assert a["axes"]["base_profit"] and a["axes"]["stress_profit"]
    assert not a["axes"]["base_excess_equal_weight"] and not a["axes"]["stress_excess_equal_weight"]
    assert not a["eligible_for_automatic_adoption"] and not a["learning_success_verified"]
    assert a["passing_windows"] == 0
    assert (p / "report.json").read_bytes() == encoded(legacy)


def test_zero_volume_refused_before_any_outcome_but_legacy_remains_replayable(tmp_path, monkeypatch):
    p, _, _ = fixture(tmp_path)
    hist = json.loads((p / "history.json").read_bytes())
    # Last holdout bar deliberately halted; reject snapshot, not an ex-post fill filter.
    hist["BTCUSDT"][-1]["v"] = 0
    (p / "history.json").write_bytes(encoded(hist))
    legacy = bridge.spot_result(p / "history.json", p / "plan.json", schema=bridge.SPOT_LEGACY_SCHEMA)
    old = p / "old.json"
    old.write_bytes(encoded(legacy))
    monkeypatch.setattr(reliability, "multiwindow", never)
    assert (
        main(
            [
                "vps-spot-study",
                "--history",
                str(p / "history.json"),
                "--plan",
                str(p / "plan.json"),
                "--out",
                str(p / "new.json"),
            ]
        )
        == 2
    )
    assert not (p / "new.json").exists()
    assert (
        main(
            [
                "verify-vps-spot",
                "--history",
                str(p / "history.json"),
                "--plan",
                str(p / "plan.json"),
                "--report",
                str(old),
            ]
        )
        == 0
    )


def test_abstention_independent_axes():
    holdout = {
        "start_ms": 1,
        "end_ms": 2,
        "strategy": None,
        "comparators": {"equal_weight_base": {"total_return": -0.5}, "equal_weight_stress": {"total_return": -0.6}},
    }
    a = reliability.assess({"holdouts": [holdout, holdout], "frozen_winner": None})
    assert a["status"] == "abstained" and a["stable_all_windows"] is None
    assert a["passing_windows"] == a["evaluated_windows"] == 0
    assert all(value is None for value in a["axes"].values())


def test_independent_risk_and_fill_gates():
    holdout = {
        "start_ms": 1,
        "end_ms": 2,
        "strategy": {
            "base": {"total_return": 0.1, "max_dd": -0.11, "n_fills": 5},
            "stress": {"total_return": 0.09, "max_dd": -0.05, "n_fills": 1},
        },
        "comparators": {"equal_weight_base": {"total_return": 0.03}, "equal_weight_stress": {"total_return": 0.02}},
    }
    a = reliability.assess({"holdouts": [holdout, holdout], "frozen_winner": {"params": {}}})
    assert a["axes"]["base_profit"] and a["axes"]["stress_excess_equal_weight"]
    assert not a["axes"]["drawdown_within_cap"] and not a["axes"]["sufficient_fills"]
    assert a["status"] == "local_axes_failed"


def test_real_cli_create_resume_export_and_verify(tmp_path, capsys, monkeypatch):
    p, m, _ = fixture(tmp_path)
    db = p / "batch.db"

    def cli(*args):
        assert main([str(a) for a in args]) == 0
        return json.loads(capsys.readouterr().out)

    created = cli("vps-batch-create", "--manifest", m, "--db", db)
    assert created["counts"] == {"completed": 0, "failed": 0, "pending": 2}
    assert cli("vps-batch-run", "--db", db, "--max-tasks", 1)["counts"]["completed"] == 1
    assert cli("vps-batch-run", "--db", db, "--max-tasks", 16)["counts"]["completed"] == 2
    monkeypatch.setattr(b, "_execute", never)
    status = cli("vps-batch-status", "--db", db)
    assert cli("vps-batch-run", "--db", db) == status
    assert status["batch_sha256"] == created["batch_sha256"]
    out = p / "export.json"
    result = cli("vps-batch-export", "--db", db, "--task", "study", "--out", out)
    assert result["result_sha256"] == digest(out.read_bytes()) == status["tasks"][0]["result_sha256"]
    assert cli("verify-vps-spot", "--history", p / "history.json", "--plan", p / "plan.json", "--report", out)[
        "verified"
    ]
    assert main(["vps-batch-export", "--db", str(db), "--task", "study", "--out", str(out)]) != 0
    assert main(["vps-batch-create", "--manifest", str(m), "--db", str(db)]) != 0


def test_interrupt_after_one_commit_and_frozen_source(tmp_path, monkeypatch):
    p, m, _ = fixture(tmp_path)
    db = p / "batch.db"
    expected_study = encoded(bridge.spot_result(p / "history.json", p / "plan.json"))
    expected_audit = encoded(bridge.audit_result(p / "fills.json", p / "contracts.json", p / "provenance.json", 100.0))
    b.create_batch(m, db)
    # Once journal exists, source mutations/deletions cannot change frozen inputs.
    (p / "history.json").unlink()
    (p / "fills.json").write_text("null", encoding="utf-8")
    real = b._execute
    calls = []

    def interrupted(desc, files):
        calls.append(desc["kind"])
        if desc["kind"] == "audit":
            raise KeyboardInterrupt
        return real(desc, files)

    monkeypatch.setattr(b, "_execute", interrupted)
    with pytest.raises(KeyboardInterrupt):
        b.run_batch(db, 2)
    assert calls == ["spot", "audit"]
    before = b.batch_status(db)
    assert before["counts"] == {"pending": 1, "completed": 1, "failed": 0}
    out = p / "study-out.json"
    b.export_result(db, "study", out)
    assert out.read_bytes() == expected_study
    calls.clear()

    def resume(desc, files):
        calls.append(desc["kind"])
        return real(desc, files)

    monkeypatch.setattr(b, "_execute", resume)
    after = b.run_batch(db, 2)
    assert calls == ["audit"]
    assert after["tasks"][0]["result_sha256"] == before["tasks"][0]["result_sha256"]
    out = p / "audit-out.json"
    b.export_result(db, "audit", out)
    assert out.read_bytes() == expected_audit


def test_invalid_task_failure_is_terminal_and_others_resume(tmp_path, monkeypatch):
    p, m, _ = fixture(tmp_path)
    hist = json.loads((p / "history.json").read_bytes())
    hist["BTCUSDT"][0]["v"] = 0
    (p / "history.json").write_bytes(encoded(hist))
    db = p / "batch.db"
    b.create_batch(m, db)
    r = b.run_batch(db, 2)
    assert r["counts"] == {"pending": 0, "completed": 1, "failed": 1}
    failure = r["tasks"][0]
    assert failure["error"]["type"] == "ValueError" and "positive candle volume" in failure["error"]["message"]
    assert failure["result_sha256"] is None
    monkeypatch.setattr(b, "_execute", never)
    assert b.run_batch(db, 16) == r
    with pytest.raises(ValueError, match="completed"):
        b.export_result(db, "study", p / "failed.json")


def test_concurrent_workers_never_duplicate_completed_task(tmp_path, monkeypatch):
    p, m, _ = fixture(tmp_path)
    db = p / "batch.db"
    b.create_batch(m, db)
    calls = []
    real = b._execute

    def counted(desc, files):
        calls.append(desc["kind"])
        return real(desc, files)

    monkeypatch.setattr(b, "_execute", counted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(b.run_batch, db, 2) for _ in range(2)]
        for future in futures:
            future.result()
    assert calls == ["spot", "audit"]
    assert b.batch_status(db)["counts"]["completed"] == 2


@pytest.mark.parametrize("change", ["duplicate_id", "duplicate_content", "traversal", "absolute", "unsupported"])
def test_invalid_manifest_never_creates_database(tmp_path, change):
    p, m, spec = fixture(tmp_path)
    if change == "duplicate_id":
        spec["tasks"][1]["id"] = "study"
    elif change == "duplicate_content":
        spec["tasks"].append(dict(spec["tasks"][0], id="copy"))
    elif change == "traversal":
        spec["tasks"][0]["plan"] = "../plan.json"
    elif change == "absolute":
        spec["tasks"][0]["plan"] = str(p / "plan.json")
    else:
        spec["tasks"][0]["kind"] = "trade"
    m.write_bytes(encoded(spec))
    db = p / "batch.db"
    with pytest.raises(ValueError):
        b.create_batch(m, db)
    assert not db.exists()


@pytest.mark.parametrize("what", ["input", "result", "failure", "foreign"])
def test_tampering_fails_closed(tmp_path, what):
    p, m, _ = fixture(tmp_path)
    db = p / "batch.db"
    if what == "foreign":
        with sqlite3.connect(db) as foreign:
            foreign.execute("CREATE TABLE unrelated (data TEXT)")
        with pytest.raises(ValueError):
            b.batch_status(db)
        return
    if what == "failure":
        (p / "history.json").write_text("null", encoding="utf-8")
    b.create_batch(m, db)
    if what != "input":
        b.run_batch(db, 2)
    with sqlite3.connect(db) as sql:
        if what == "input":
            sql.execute("UPDATE inputs SET raw=? WHERE task_id='study' AND role='history'", (b"{}",))
        elif what == "result":
            sql.execute("UPDATE tasks SET result=? WHERE id='study'", (b"{}",))
        else:
            sql.execute("UPDATE tasks SET error=? WHERE id='study'", (b"{}",))
    with pytest.raises(ValueError, match="digest"):
        b.batch_status(db)
    with pytest.raises(ValueError, match="digest"):
        b.run_batch(db)


def test_raw_capture_bytes_frozen_and_reconstructed(tmp_path):
    from evoquant.vps_reference.spot_capture import SOURCE

    p, m, spec = fixture(tmp_path)
    plan = json.loads((p / "plan.json").read_bytes())
    plan["source"] = SOURCE
    (p / "plan.json").write_bytes(encoded(plan))
    hist = json.loads((p / "history.json").read_bytes())
    capture = p / "capture"
    capture.mkdir()
    pages = []
    for symbol, rows in hist.items():
        cursor = rows[-1]["t"] + 86400000
        for n, group in enumerate((rows[-100:], rows[:-100])):
            payload = [
                [str(row["t"]), *[str(row[k]) for k in ("o", "h", "l", "c", "v")], "0", "0", "1"]
                for row in reversed(group)
            ]
            raw = encoded({"code": "0", "data": payload})
            name = f"{symbol}-{n}.json"
            (capture / name).write_bytes(raw)
            inst = plan["symbols"][symbol]
            pages.append(
                {
                    "symbol": symbol,
                    "instrument": inst,
                    "filename": name,
                    "url": f"{SOURCE}?instId={inst}&bar=1Dutc&limit=100&after={cursor}",
                    "retrieved_at_utc": "2025-01-01T00:00:00Z",
                    "raw_sha256": digest(raw),
                    "bytes": len(raw),
                    "rows": len(group),
                }
            )
            cursor = group[0]["t"]
    receipt = {
        "pages": pages,
        "history_file_sha256": digest(
            json.dumps(hist, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ),
    }
    (p / "receipt.json").write_bytes(encoded(receipt))
    expected = bridge.spot_result(p / "history.json", p / "plan.json", p / "receipt.json", capture)
    spec["tasks"][0].update(receipt="receipt.json", capture_dir="capture")
    m.write_bytes(encoded(spec))
    db = p / "batch.db"
    b.create_batch(m, db)
    for file in capture.iterdir():
        file.unlink()
    capture.rmdir()
    (p / "receipt.json").unlink()
    assert b.run_batch(db)["counts"]["completed"] == 1
    result = p / "capture-study.json"
    b.export_result(db, "study", result)
    assert result.read_bytes() == encoded(expected)
    assert expected["source"]["raw_capture_verified"]


def test_thin_holdouts_and_v2_replay(tmp_path):
    from evoquant.studio2_tools import visible_result

    p, _, _ = fixture(tmp_path)
    history = p / "history.json"
    plan = p / "plan.json"
    hist = json.loads(history.read_bytes())
    for bars in hist.values():
        for bar in bars[100:]:
            bar["v"] = 0.001
    history.write_bytes(encoded(hist))
    old = bridge.spot_result(history, plan, schema=bridge.SPOT_V2)
    assert "liquidity_policy" not in old["reference"]
    (p / "report.json").write_bytes(encoded(old))
    assert reopen_vps_spot(p)["report"] == old
    new = bridge.spot_result(history, plan)
    ref = new["reference"]
    assert ref["eligible_count"] == old["reference"]["eligible_count"] > 0
    assert not ref["assessment"]["axes"]["within_liquidity"]
    assert ref["holdouts"][0]["strategy"]["base"]["liquidity"]["blocked"]["entry"]
    (p / "report.json").write_bytes(encoded(new))
    review = visible_result(reopen_vps_spot(p))["review"]
    assert "within_liquidity" in review["windows"][0]["failed"]

    for bars in hist.values():
        for bar in bars[:100]:
            bar["v"] = 0.001
    history.write_bytes(encoded(hist))
    ref = bridge.spot_result(history, plan)["reference"]
    assert ref["eligible_count"] == 0
    assert ref["liquidity_policy"]["blocked_training_candidates"] == ref["candidate_count"]
    assert ref["assessment"]["axes"]["within_liquidity"] is None


def test_exit_uses_previous_closed_volume_and_keeps_rejected_position(tmp_path):
    from evoquant.vps_reference.research import replay

    p, _, _ = fixture(tmp_path)
    history = json.loads((p / "history.json").read_bytes())

    def run(data):
        return replay(data, bar="1d", as_of_ms=1720000000000, initial=1000,
                      allow_short=False, cap_prior_volume=True, params={"take_profit": 0.03})

    buy, sell = run(history)["trades"][:2]
    assert buy["side"] == "buy" and sell["side"] == "sell"
    sample = {s: [b for b in bars if b["t"] <= sell["execution_ts_ms"]] for s, bars in history.items()}
    bars = sample[sell["symbol"]]
    bars[-1]["v"] = 0.001
    assert run(sample)["trades"] == [buy, sell]
    bars[-2]["v"] = 0.001
    result = run(sample)
    assert result["trades"] == [buy]
    assert result["open_positions"] == 1
    assert result["liquidity"]["blocked"] == {"entry": 0, "exit": 1}
    assert 0 < result["liquidity"]["peak_prior_share"] <= 0.01


def test_replay_pool_reserve(tmp_path):
    from evoquant.vps_reference.research import replay

    p, _, _ = fixture(tmp_path)
    history = json.loads((p / "history.json").read_bytes())
    result = replay(history, bar="1d", as_of_ms=1720000000000, initial=1000, allow_short=False,
                    pool_profile="conservative", max_positions=2)
    assert result["trades"]
    for row in result["equity"][1:]:
        assert row["slot_limit"] <= 2
        assert row["entry_cash"] <= max(0, row["cash"] - row["equity"] * .4) + 1e-8
