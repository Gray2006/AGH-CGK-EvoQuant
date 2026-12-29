import json
from pathlib import Path

import pytest

from evoquant import vps_bridge as v
from evoquant.cli import main
from evoquant.desktop_service import reopen_vps_audit, reopen_vps_spot, vps_audit_experiment, vps_spot_experiment
from evoquant.report import encoded


def test_new_cli_and_old_reference_independent(tmp_path):
    p = tmp_path / "fixture"
    assert main(["vps-reference-demo", "--out", str(p)]) == 0
    report = p / "report.json"
    args = ["--history", str(p / "history.json"), "--plan", str(p / "plan.json")]
    assert main(["vps-spot-study", *args, "--out", str(report)]) == 0
    r = json.loads(report.read_bytes())
    assert r["schema"] == v.SPOT_SCHEMA and r["model_calls"] == 0 and not r["automatic_deployment"]
    assert len(r["reference"]["holdouts"]) == 2 and not r["source"]["raw_capture_verified"]
    assert main(["verify-vps-spot", *args, "--report", str(report)]) == 0
    assert main(["vps-spot-study", *args, "--out", str(report)]) != 0
    r["reference"]["eligible_count"] += 1
    report.write_bytes(encoded(r))
    assert main(["verify-vps-spot", *args, "--report", str(report)]) != 0


def test_audit_unknown_fee_and_bound_equity(tmp_path):
    p = tmp_path / "fixture"
    v.demo(p)
    report = p / "audit.json"
    args = [
        "--fills",
        str(p / "fills.json"),
        "--contracts",
        str(p / "contracts.json"),
        "--provenance",
        str(p / "provenance.json"),
        "--initial-equity",
        "100",
    ]
    assert main(["vps-fill-audit", *args, "--out", str(report)]) == 0
    r = json.loads(report.read_bytes())["reference"]
    assert r["unknown_fill_share"] == 0.75 and r["total"]["net"] == pytest.approx(-0.13)
    assert r["total"]["notional"] == 600 and r["turnover_over_initial_equity"] == 6
    assert main(["verify-vps-audit", *args, "--report", str(report)]) == 0
    args[-1] = "200"
    assert main(["verify-vps-audit", *args, "--report", str(report)]) != 0


def test_private_input_malformed_and_receipt_pair(tmp_path):
    p = tmp_path / "fixture"
    v.demo(p)
    with pytest.raises(ValueError):
        v.spot_result(p / "history.json", p / "plan.json", p / "plan.json")
    h = p / "history.json"
    h.write_text('{"a":1,"a":2}')
    with pytest.raises(ValueError, match="duplicate"):
        v.spot_result(h, p / "plan.json")
    f = p / "fills.json"
    f.write_text('[{"a":NaN}]')
    with pytest.raises(ValueError, match="nonfinite"):
        v.audit_result(f, p / "contracts.json")


def test_local_gui_service_results_and_replay(tmp_path):
    x = vps_spot_experiment(tmp_path, None, None, None)
    assert x["verified"] and reopen_vps_spot(x["path"]) == x
    y = vps_audit_experiment(tmp_path, None, None, None, "")
    assert y["verified"] and reopen_vps_audit(y["path"]) == y


def test_license_included_and_no_gateway():
    root = Path(__file__).resolve().parents[1] / "src/evoquant/vps_reference"
    assert "Copyright (c) 2026 Gray2006" in (root / "LICENSE.txt").read_text(encoding="utf-8-sig")
    for p in root.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "import requests" not in text and "urllib.request" not in text and "OKX_API_KEY" not in text
        assert "from .. import model" not in text and "from .store import" not in text
