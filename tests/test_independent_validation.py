import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from evoquant.cli import main
from evoquant.data import FIELDS
from evoquant.engine import Config
from evoquant.independent_validation import (
    MANIFEST_SCHEMA,
    holm_adjust,
    sign_pvalue,
    validation_report,
    verify_validation,
    write_demo,
)
from evoquant.report import digest, encoded
from evoquant.strategy_dsl import SCHEMA


def test_exact_sign_and_holm_adjustments():
    assert sign_pvalue(12, 0) == Fraction(1, 4096)
    assert sign_pvalue(0, 12) == Fraction(1)
    assert sign_pvalue(11, 0) is None
    assert sign_pvalue(6, 6) == Fraction(2510, 4096)
    adjusted = holm_adjust({"a": Fraction(1, 100), "b": Fraction(4, 100), "c": None})
    assert adjusted == {"a": Fraction(3, 100), "b": Fraction(8, 100), "c": None}
    assert holm_adjust({"a": Fraction(1, 10), "b": Fraction(3, 20)}) == {"a": Fraction(1, 5), "b": Fraction(1, 5)}


def test_descriptive_fixture_and_cli_replay(tmp_path):
    root = tmp_path / "fixture"
    assert main(["external-demo", "--out", str(root)]) == 0
    manifest = root / "manifest.json"
    out = tmp_path / "result.json"
    assert main(["external-validate", "--manifest", str(manifest), "--out", str(out)]) == 0
    assert main(["verify-external", str(out), "--manifest", str(manifest)]) == 0
    r = json.loads(out.read_bytes())
    assert r["statistical_status"] == "descriptive_only"
    assert all(v["conditional_holm_p"] is None for v in r["summary"].values())
    r["summary"]["fast_trend"]["wins"] += 1
    assert not verify_validation(manifest, r)


def independent_fixture(root, n=12, overlapping=False):
    episodes = []
    for j in range(n):
        rows = [",".join(FIELDS)]
        price = Decimal(100 + j)
        for i in range(40):
            day = date(2020, 1, 1) + timedelta(days=(0 if overlapping else j * 45) + i)
            end = price + Decimal(j + 1) / 100
            rows.append(f"{day},{price},{end},100000,1")
            price = end
        raw = ("\n".join(rows) + "\n").encode()
        file = root / f"episode-{j}.csv"
        file.write_bytes(raw)
        episodes.append({"id": f"episode_{j}", "csv": file.name, "sha256": digest(raw)})
    m = {
        "schema": MANIFEST_SCHEMA,
        "training_cutoff": "2019-12-31",
        "independence": {
            "mode": "declared_independent",
            "basis": "Unit test assumption only; deterministic mechanism fixture is not evidence of independence.",
        },
        "hypotheses": [
            {"id": "fast", "spec": {"schema": SCHEMA, "expression": "close > sma(5)", "parameters": {}}},
            {"id": "slow", "spec": {"schema": SCHEMA, "expression": "close > sma(30)", "parameters": {}}},
        ],
        "episodes": episodes,
        "config": asdict(Config(fee_fixed="0", fee_bps="0", slippage_bps="0")),
    }
    path = root / "manifest.json"
    path.write_bytes(encoded(m))
    return path


def test_conditional_inference_and_holm_on_known_synthetic_outcomes(tmp_path):
    path = independent_fixture(tmp_path)
    r = validation_report(path)
    assert r["statistical_status"] == "conditional_on_external_independence"
    assert not r["independence_verified"]
    assert r["summary"]["fast"]["wins"] == 12
    assert r["summary"]["fast"]["conditional_sign_p"] == {"numerator": 1, "denominator": 4096}
    assert r["summary"]["fast"]["conditional_holm_p"] == {"numerator": 1, "denominator": 2048}
    assert r["summary"]["slow"]["conditional_rejection_at_0_05"] is False
    assert verify_validation(path, r)


@pytest.mark.parametrize("overlap,n", [(True, 12), (False, 11)])
def test_abstain_on_overlap_or_insufficient_episode_count(tmp_path, overlap, n):
    r = validation_report(independent_fixture(tmp_path, n, overlap))
    assert r["statistical_status"] == "descriptive_only"
    assert all(v["conditional_holm_p"] is None for v in r["summary"].values())


@pytest.mark.parametrize("mutation", ["data", "duplicate", "path", "spec", "cutoff"])
def test_manifest_tamper_duplicate_and_unsafe_inputs(tmp_path, mutation):
    path = write_demo(tmp_path / "fixture")
    m = json.loads(path.read_bytes())
    if mutation == "data":
        (path.parent / m["episodes"][0]["csv"]).write_text("tampered")
    elif mutation == "duplicate":
        m["episodes"][1].update({"csv": m["episodes"][0]["csv"], "sha256": m["episodes"][0]["sha256"]})
    elif mutation == "path":
        m["episodes"][0]["csv"] = "../secret.csv"
    elif mutation == "cutoff":
        m["training_cutoff"] = "2021-01-01"
    else:
        m["hypotheses"][0]["spec"]["expression"] = "__import__('os')"
    path.write_bytes(encoded(m))
    with pytest.raises(ValueError):
        validation_report(path)


def test_desktop_external_snapshot_freeze(tmp_path):
    from evoquant.desktop_service import external_experiment, reopen_external

    original = write_demo(tmp_path / "fixture")
    result = external_experiment(tmp_path / "workspace", original)
    assert result["verified"] and reopen_external(result["path"]) == result
    original.write_text("changed")
    assert reopen_external(result["path"]) == result
    (result["path"] / "episodes/demo_0.csv").write_text("changed")
    with pytest.raises(ValueError):
        reopen_external(result["path"])


def test_external_declared_market_profiles(tmp_path):
    from evoquant.transfer import transfer_fixtures

    manifest_path = write_demo(tmp_path / "fixture")
    manifest = json.loads(manifest_path.read_bytes())
    manifest["episodes"] = []
    for name, (profile, raw) in sorted(transfer_fixtures().items()):
        csv = manifest_path.parent / (name + ".csv")
        csv.write_bytes(raw)
        cfg = manifest_path.parent / (name + ".json")
        cfg.write_bytes(encoded(asdict(profile)))
        manifest["episodes"].append(
            {
                "id": name,
                "csv": csv.name,
                "sha256": digest(raw),
                "profile": cfg.name,
                "profile_sha256": digest(cfg.read_bytes()),
            }
        )
    manifest_path.write_bytes(encoded(manifest))
    report = validation_report(manifest_path)
    assert len(report["episodes"]) == 4 and all(e["market_profile_sha256"] for e in report["episodes"])
    assert report["statistical_status"] == "descriptive_only"
    assert verify_validation(manifest_path, report)
