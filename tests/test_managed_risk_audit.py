from copy import deepcopy
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from evoquant import managed_risk_audit as r
from evoquant.report import encoded


def test_five_fixed_steps_respect_frozen_account_limits():
    seen = []
    m = r.demo()
    m["overrides"] = {"max_allocation": "0.55", "max_asset_weight": "0.17", "max_drawdown": "0.05", "rebalance_every": 6}
    for tier in r.NAMES:
        m["mode"] = tier
        outputs = r.plan(m)["recommendations"]
        ready = outputs[6]
        assert ready["tier"] == tier and ready["new_exposure_allowed"]
        assert ready["required_action"] == "apply_ceiling_only"
        l = ready["limits"]
        seen.append(Decimal(l["max_allocation"]))
        for k in ("max_allocation", "max_asset_weight", "max_drawdown"):
            assert Decimal(l[k]) <= Decimal(m["overrides"][k]) <= Decimal(m["account_limits"][k])
        assert l["rebalance_every"] >= 6
        assert all(not x["new_exposure_allowed"] for x in outputs[:6])
    assert seen == sorted(seen) and seen[0] < seen[-1]


def test_dynamic_hysteresis_downgrade_and_latched_stop():
    outputs = r.plan(r.demo())["recommendations"]
    assert [outputs[i]["tier"] for i in [6, 8, 11, 14, 18]] == ["conservative", "balanced", "growth", "aggressive", "defensive"]
    assert outputs[6]["upgrade_streak"] == 1 and outputs[7]["upgrade_streak"] == 2
    assert outputs[18]["reason"] == "immediate_downgrade"
    assert outputs[22]["new_exposure_allowed"] and not outputs[23]["new_exposure_allowed"]
    assert outputs[23]["latched_stop"] and outputs[24]["latched_stop"]
    assert outputs[24]["required_action"] == "risk_reduction_only"
    assert all(Decimal(x["limits"]["max_allocation"]) <= Decimal("0.80") for x in outputs)


def test_future_mutation_does_not_change_any_earlier_decision_or_digest():
    m = r.demo()
    expected = r.plan(m)
    changed = deepcopy(m)
    changed["rows"][15]["equity"] = "3000"
    changed["rows"][15]["closes"]["DEMO-A"] = "15"
    changed["rows"][15]["source_sha256"] = "a" * 64
    actual = r.plan(changed)
    assert expected["recommendations"][:16] == actual["recommendations"][:16]
    assert expected["manifest_sha256"] != actual["manifest_sha256"]
    assert actual["recommendations"][16]["latched_stop"]


def test_delayed_evidence_not_leaked_to_digest_and_recovers_only_when_known():
    m = r.demo()
    m["rows"][8]["available_at"] = m["rows"][10]["close_at"]
    changed = deepcopy(m)
    changed["rows"][8]["equity"] = "10040"
    a, b = [r.plan(x)["recommendations"] for x in (m, changed)]
    assert a[:11] == b[:11]
    assert not any(x["new_exposure_allowed"] for x in a[9:11])
    assert a[11]["new_exposure_allowed"]
    assert a[11]["prior_prefix_sha256"] != b[11]["prior_prefix_sha256"]


@pytest.mark.parametrize("quality", ["missing", "stale"])
def test_missing_or_stale_blocks_all_new_exposure_until_complete_manifest(quality):
    m = r.demo()
    m["rows"][9].update(quality=quality, available_at=None, closes=None, equity=None, source_sha256=None)
    outputs = r.plan(m)["recommendations"]
    assert outputs[9]["new_exposure_allowed"]
    assert all(not x["new_exposure_allowed"] for x in outputs[10:])
    assert outputs[10]["metrics"] is None
    assert outputs[10]["required_action"] == "hold_no_new_exposure"


def test_zero_equity_latches_stop_without_division_by_zero():
    m = r.demo()
    m["rows"][0]["equity"] = "0"
    assert r.plan(m)["recommendations"][1]["latched_stop"]
    assert all(not x["new_exposure_allowed"] for x in r.plan(m)["recommendations"])


@pytest.mark.parametrize("mutate", [
    lambda m: m["overrides"].update(max_allocation="0.99"),
    lambda m: m["overrides"].update(rebalance_every=1),
    lambda m: m["rows"][1].update(available_at="2024-01-02T12:00:00Z"),
    lambda m: m["rows"][1].update(open_at=m["rows"][0]["open_at"]),
    lambda m: m["rows"][1].update(source_sha256="unbound"),
    lambda m: m["rows"][1].update(quality="missing"),
    lambda m: m["rows"][1]["closes"].update({"DEMO-A": "NaN"}),
    lambda m: m["rows"][1]["closes"].update({"DEMO-A": 100}),
    lambda m: m.update(confirmations=True),
    lambda m: m.update(symbols=["DEMO-A", "DEMO-A"]),
    lambda m: m.update(mode="unbounded"),
])
def test_strict_contract_rejection(mutate):
    m = r.demo()
    mutate(m)
    with pytest.raises(ValueError):
        r.plan(m)


def test_replay_and_decimal_context_and_cli(tmp_path: Path):
    m = r.demo()
    expected = r.plan(m)
    with localcontext() as ctx:
        ctx.prec = 9
        assert r.plan(m) == expected
    assert r.verify(m, expected)
    forged = deepcopy(expected)
    forged["recommendations"][6]["limits"]["max_allocation"] = "1"
    with pytest.raises(ValueError, match="mismatch"):
        r.verify(m, forged)
    manifest, report = tmp_path / "manifest.json", tmp_path / "report.json"
    assert r.main(["--demo-out", str(manifest)]) == 0
    assert r.main(["--manifest", str(manifest), "--out", str(report)]) == 0
    assert report.read_bytes() == encoded(expected)
    assert r.main(["--manifest", str(manifest), "--verify", str(report)]) == 0
    with pytest.raises(FileExistsError):
        r.main(["--manifest", str(manifest), "--out", str(report)])


def test_duplicate_json_key_and_missing_path(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text('{"mode":"dynamic","mode":"aggressive"}')
    with pytest.raises(ValueError, match="duplicate"):
        r.main(["--manifest", str(p), "--out", str(tmp_path / "r.json")])
