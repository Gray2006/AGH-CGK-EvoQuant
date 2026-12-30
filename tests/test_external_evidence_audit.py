import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from evoquant import independent_validation as legacy
from evoquant.data import FIELDS
from evoquant.engine import Config
from evoquant.external_evidence_audit import (
    AUDIT_SCHEMA,
    VALIDATION_SCHEMA,
    WINDOW,
    audit_report,
    audited_validation_report,
    main,
    verify,
)
from evoquant.report import digest, encoded
from evoquant.strategy_dsl import SCHEMA


def _shape(n=40, start=100, slope=1):
    p = D(start)
    rows = []
    for i in range(n):
        # Distinguish both the within-session and next-open transition.
        opening = p + D(i % 3) / 10
        closing = opening + D(slope) + D(i % 5) / 10
        rows.append((opening, closing))
        p = closing
    return rows


def _manifest(root, shapes, *, declared=True, overlapping=False):
    root.mkdir(exist_ok=True)
    entries = []
    for j, shape in enumerate(shapes):
        rows = [",".join(FIELDS)]
        for i, (op, close) in enumerate(shape):
            day = date(2020, 1, 1) + timedelta(days=(0 if overlapping else j * 100) + i)
            rows.append(f"{day},{op},{close},{100000 + j},1")
        raw = ("\n".join(rows) + "\n").encode()
        p = root / f"episode-{j:02}.csv"
        p.write_bytes(raw)
        entries.append({"id": f"ep{j:02}", "csv": p.name, "sha256": digest(raw)})
    manifest = {
        "schema": legacy.MANIFEST_SCHEMA,
        "training_cutoff": "2019-12-31",
        "independence": {
            "mode": "declared_independent" if declared else "descriptive",
            "basis": "Synthetic deterministic test fixture; no factual independence claim.",
        },
        "hypotheses": [
            {"id": "fast", "spec": {"schema": SCHEMA, "expression": "close > sma(5)", "parameters": {}}},
            {"id": "slow", "spec": {"schema": SCHEMA, "expression": "close > sma(30)", "parameters": {}}},
        ],
        "episodes": entries,
        "config": asdict(Config(initial_cash="1000000", fee_fixed="0", fee_bps="0", slippage_bps="0")),
    }
    p = root / "manifest.json"
    p.write_bytes(encoded(manifest))
    return p


def _scale(shape, factor):
    return [(a * factor, b * factor) for a, b in shape]


def test_reproduced_false_independence_gate_is_blocked_without_rewriting_legacy(tmp_path):
    manifest = _manifest(tmp_path, [_scale(_shape(), i + 1) for i in range(12)])
    old = legacy.validation_report(manifest)
    # The former contract cannot detect an identical price shape disguised by
    # date, positive scale and volume. Real engine runs produce 12 wins.
    assert old["statistical_status"] == "conditional_on_external_independence"
    assert old["summary"]["fast"]["wins"] == 12
    assert old["summary"]["fast"]["conditional_sign_p"] == {"numerator": 1, "denominator": 4096}
    assert old["summary"]["fast"]["conditional_holm_p"] == {"numerator": 1, "denominator": 2048}
    assert old["summary"]["fast"]["conditional_rejection_at_0_05"] is True
    report = audited_validation_report(manifest)
    assert report["schema"] == VALIDATION_SCHEMA
    pre = report["audit"]
    assert pre["schema"] == AUDIT_SCHEMA and not pre["conditional_inference_allowed"]
    assert pre["reasons"] == ["cross_episode_price_path_reuse"]
    assert len(pre["reused_path_pairs"]) == 66 and all(w["full_length_paths_equal"] for w in pre["reused_path_pairs"])
    new = report["constrained_result"]
    assert new["statistical_status"] == "descriptive_only"
    assert len(new["episodes"]) == 12
    assert [r["outcomes"] for r in new["episodes"]] == [r["outcomes"] for r in old["episodes"]]
    assert new["summary"]["fast"]["wins"] == 12
    assert all(
        row["conditional_sign_p"] is row["conditional_holm_p"] is row["conditional_rejection_at_0_05"] is None
        for row in new["summary"].values()
    )
    assert legacy.verify_validation(manifest, old)
    assert verify(manifest, report)


def test_shifted_partial_scaled_copy_is_detected_exactly(tmp_path):
    shape = _shape(47)
    # A shorter reused middle slice with an unrelated prefix/suffix means
    # whole-path uniqueness is not enough.
    copied = _scale(shape[7 : 7 + WINDOW], D("2.5"))
    other = _shape(5, 800, 9) + copied + _shape(8, 77, 3)
    report = audit_report(_manifest(tmp_path, [shape, other], declared=False))
    [w] = report["reused_path_pairs"]
    assert not w["full_length_paths_equal"]
    assert w["a"]["start_index"] == 7 and w["b"]["start_index"] == 5
    assert w["a"]["stop_index_exclusive"] == 7 + WINDOW
    assert w["b"]["stop_index_exclusive"] == 5 + WINDOW
    assert not report["conditional_inference_allowed"]


def test_short_or_perturbed_copy_is_not_certified(tmp_path):
    shape = _shape(45)
    # Only 21 consecutive proportional observations, followed by a different path.
    other = _scale(shape[: WINDOW - 1], 3) + _shape(20, 2000, 7)
    report = audit_report(_manifest(tmp_path, [shape, other], declared=False))
    assert report["reused_path_pairs"] == []
    assert not report["independence_verified"]
    assert not report["conditional_inference_allowed"]


def test_distinct_declared_paths_can_only_retain_conditional_inference(tmp_path):
    report = audit_report(_manifest(tmp_path, [_shape(start=100 + j * 11, slope=1 + j) for j in range(12)]))
    assert report["reused_path_pairs"] == []
    assert report["conditional_inference_allowed"]
    assert report["status"] == "conditional_on_external_independence"
    assert not report["independence_verified"] and not report["automatic_deployment"]
    assert report["total_checked_windows"] == 12 * (40 - WINDOW + 1)


def test_flat_repetition_conservatively_blocks_and_witness_count_bounded(tmp_path):
    shapes = [[(D(100 * k), D(100 * k))] * 100 for k in (1, 2, 3)]
    report = audit_report(_manifest(tmp_path, shapes))
    assert len(report["reused_path_pairs"]) == 3
    assert report["total_checked_windows"] == 3 * (100 - WINDOW + 1)
    assert all(w["a"]["start_index"] == w["b"]["start_index"] == 0 for w in report["reused_path_pairs"])
    assert report["reasons"] == ["cross_episode_price_path_reuse", "legacy_independence_prerequisites_not_met"]


def test_preflight_has_no_outcome_access_and_frozen_source_hashes(tmp_path, monkeypatch):
    manifest = _manifest(tmp_path, [_shape(), _shape(start=77, slope=2)])

    def no_run(*a, **k):
        pytest.fail("preflight may not execute a strategy")

    monkeypatch.setattr(legacy, "run", no_run)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report = audit_report(manifest)
    assert not report["outcomes_evaluated"] and report["model_calls"] == 0
    assert verify(manifest, report)
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report["total_checked_windows"] += 1
    assert not verify(manifest, report)
    next(p for p in tmp_path.iterdir() if p.suffix == ".csv").write_text("tampered")
    with pytest.raises(ValueError):
        audit_report(manifest)


def test_cli_exclusive_outputs_and_verified_report(tmp_path):
    manifest = legacy.write_demo(tmp_path / "fixture")
    audit, result = tmp_path / "audit.json", tmp_path / "result.json"
    assert main(["preflight", "--manifest", str(manifest), "--out", str(audit)]) == 0
    assert main(["validate", "--manifest", str(manifest), "--out", str(result)]) == 0
    assert json.loads(audit.read_bytes()) == json.loads(result.read_bytes())["audit"]
    assert main(["verify", "--manifest", str(manifest), str(result)]) == 0
    before = Path(audit).read_bytes()
    assert main(["preflight", "--manifest", str(manifest), "--out", str(audit)]) == 2
    assert before == Path(audit).read_bytes()
    report = json.loads(result.read_bytes())
    report["constrained_result"]["summary"]["fast_trend"]["wins"] += 1
    result.write_bytes(encoded(report))
    assert main(["verify", "--manifest", str(manifest), str(result)]) == 2


def test_desktop_workbench_audit_selection_and_replay(tmp_path):
    from evoquant.studio2 import Studio2

    manifest = _manifest(tmp_path / "inputs", [_shape(), _scale(_shape(), 2)])
    app = Studio2(tmp_path / "workspace")
    # The browser bridge does not accept a fabricated local path. Use the existing native-picker token contract.
    assert not app.run_action("external-audit", {"manifest": str(manifest)})["ok"]
    token = app._tools._register_selection("external-audit", "manifest", manifest)["token"]
    result = app.run_action("external-audit", {"manifest": token, "mode": "验证并复算"})
    assert result["ok"], result
    data = result["result"]["data"]
    assert data["verified"] and data["复用样本对数"] == 1 and not data["允许条件统计推断"]
    replay = app.run_action("replay", {"run": data["path"]})
    assert replay["ok"] and replay["result"]["data"]["verified"]
    assert replay["result"]["data"]["复用样本对数"] == 1
    assert (tmp_path / "workspace" / data["path"] / "manifest.json").is_file()
    assert manifest.is_file()
