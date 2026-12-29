from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from evoquant import account_reconcile as ar
from evoquant.report import digest, encoded

ROOT = Path(__file__).resolve().parents[1]
START, END = 1704067200000, 1704153600000


def fixture(tmp_path):
    root = tmp_path / "input"
    ar.demo(root)
    return root / "manifest.json"


def mutate(manifest, stream, transform):
    plan = json.loads(manifest.read_bytes())
    path = manifest.parent / plan["inputs"][stream]["path"]
    data = json.loads(path.read_bytes())
    transformed = transform(data)
    if transformed is not None:
        data = transformed
    raw = encoded(data)
    path.write_bytes(raw)
    plan["inputs"][stream]["sha256"] = digest(raw)
    manifest.write_bytes(encoded(plan))


def omit(manifest, *streams):
    plan = json.loads(manifest.read_bytes())
    for stream in streams:
        del plan["inputs"][stream]
    manifest.write_bytes(encoded(plan))


def test_exact_reconciliation_and_attribution_read_only_cli(tmp_path):
    m = fixture(tmp_path)
    root = m.parent
    before = {p.name: digest(p.read_bytes()) for p in root.iterdir()}
    r = ar.audit(m)
    assert r == ar.audit(m)
    assert r["status"] == "locally_reconciled" and r["all_monetary_evidence_declared_complete"]
    assert r["equity_change"] == "111"
    assert r["wallet_change"] == "106"
    assert r["known_components"] == {
        "external_scope_cashflows": "80",
        "gross_realized_fill_pnl": "30",
        "signed_trading_fees": "-2",
        "signed_funding": "-3",
        "explicit_other_equity_adjustments": "1",
        "unrealized_pnl_change": "5",
    }
    assert r["cashflow_adjusted_equity_change_not_return"] == "31"
    assert set(r["differences"].values()) == {"0"}
    assert r["positions"][0]["declared_position_upnl_total"] == "10"
    assert r["positions"][1]["positions"][0]["side"] == "short"
    assert r["positions"][1]["calculated_position_upnl_total"] == "15"
    assert r["fill_attribution"]["unknown_module_count"] == 1
    assert r["fill_attribution"]["by_declared_module"]["unknown"]["signed_trading_fees"] == "-0.75"
    assert r["fill_attribution"]["total"]["all_fill_notional"] == "180"
    assert r["risk_events"]["count"] == 1 and not r["risk_events"]["monetary_effect_counted"]
    assert r["risk_event_coverage_declared_complete"]
    assert not r["module_attribution_complete_declared"] and not r["full_review_evidence_declared_complete"]
    assert not any(
        r[k]
        for k in (
            "account_reconstruction_certified",
            "external_completeness_authenticated",
            "investment_return_certified",
            "automatic_deployment",
        )
    )
    assert r["model_calls"] == 0 and r["no_account_access"]
    assert before == {p.name: digest(p.read_bytes()) for p in root.iterdir()}
    output = tmp_path / "report.json"
    cmd = [sys.executable, "-m", "evoquant.account_reconcile", "--manifest", str(m)]
    opts = {"cwd": ROOT, "env": {**os.environ, "PYTHONPATH": str(ROOT / "src")}, "capture_output": True, "text": True}
    assert subprocess.run([*cmd, "--out", str(output)], check=False, **opts).returncode == 0
    assert output.read_bytes() == encoded(r)
    assert subprocess.run([*cmd, "--out", str(output)], check=False, **opts).returncode != 0
    assert subprocess.run([*cmd, "--verify", str(output)], check=False, **opts).returncode == 0
    output.write_bytes(b"{}")
    assert subprocess.run([*cmd, "--verify", str(output)], check=False, **opts).returncode != 0


def test_missing_stream_distinct_from_explicit_empty_even_zero_residual(tmp_path):
    m = fixture(tmp_path)
    # Adjust the equity amount to numerically balance without adjustment evidence.
    mutate(m, "equity", lambda rows: [rows[0], {**rows[1], "equity": "1110", "wallet_balance": "1095"}])
    omit(m, "adjustments")
    r = ar.audit(m)
    assert r["status"] == "insufficient_evidence"
    assert r["differences"]["equity_delta_minus_known_components"] == "0"
    assert r["known_components"]["explicit_other_equity_adjustments"] is None
    assert "adjustments" in r["missing_or_incomplete_monetary_streams"]
    assert not r["all_monetary_evidence_declared_complete"]


def test_partial_stream_can_balance_but_never_qualifies_as_complete(tmp_path):
    m = fixture(tmp_path)
    p = json.loads(m.read_bytes())
    p["inputs"]["funding"]["coverage"]["completeness"] = "partial"
    m.write_bytes(encoded(p))
    r = ar.audit(m)
    assert r["status"] == "insufficient_evidence"
    assert r["known_components"]["signed_funding"] == "-3"
    assert r["differences"]["equity_delta_minus_known_components"] == "0"
    assert "funding" in r["missing_or_incomplete_monetary_streams"]


def test_nonzero_residual_not_assigned_automatically(tmp_path):
    m = fixture(tmp_path)
    mutate(m, "equity", lambda rows: [rows[0], {**rows[1], "equity": "1113", "wallet_balance": "1098"}])
    r = ar.audit(m)
    assert r["status"] == "unexplained_difference" and r["all_monetary_evidence_declared_complete"]
    assert r["differences"]["equity_delta_minus_known_components"] == "2"
    assert r["differences"]["wallet_delta_minus_known_components"] == "2"
    assert r["known_components"]["explicit_other_equity_adjustments"] == "1"
    assert r["differences"]["closing_equity_minus_wallet_and_upnl"] == "0"


def test_wallet_upnl_components_missing_not_inferred(tmp_path):
    m = fixture(tmp_path)
    mutate(m, "equity", lambda rows: [rows[0], {**rows[1], "wallet_balance": None, "unrealized_pnl": None}])
    omit(m, "positions")
    r = ar.audit(m)
    assert r["status"] == "insufficient_evidence"
    assert r["wallet_change"] is None and r["known_components"]["unrealized_pnl_change"] is None
    assert r["differences"]["closing_equity_minus_wallet_and_upnl"] is None
    assert r["differences"]["closing_snapshot_upnl_minus_declared_positions"] is None


def test_position_model_mismatch_even_when_aggregate_wallet_reconciles(tmp_path):
    m = fixture(tmp_path)

    def change(rows):
        rows[1]["positions"][0]["mark_price"] = "68"
        return rows

    mutate(m, "positions", change)
    r = ar.audit(m)
    assert r["differences"]["equity_delta_minus_known_components"] == "0"
    assert r["positions"][1]["calculated_position_upnl_total"] == "16"
    assert r["differences"]["closing_snapshot_upnl_minus_calculated_positions"] == "-1"
    assert r["individual_position_mismatch_count"] == 1
    assert r["status"] == "unexplained_difference"


def test_missing_contract_specs_do_not_invent_face_values(tmp_path):
    m = fixture(tmp_path)
    mutate(m, "contracts", lambda p: {k: v for k, v in p.items() if not k.startswith("ART-B")})
    r = ar.audit(m)
    assert r["status"] == "insufficient_evidence"
    assert r["missing_contract_specifications"] == ["ART-B-USDT-SWAP"]
    assert r["fill_attribution"]["total"]["all_fill_notional"] is None
    assert r["positions"][1]["calculated_position_upnl_total"] is None
    assert r["known_components"]["gross_realized_fill_pnl"] == "30"


def test_risk_and_module_evidence_distinct_from_monetary_reconciliation(tmp_path):
    m = fixture(tmp_path)
    omit(m, "risk_events", "provenance")
    r = ar.audit(m)
    assert r["status"] == "locally_reconciled"
    assert not r["risk_event_coverage_declared_complete"]
    assert r["risk_events"] is None and r["fill_attribution"]["unknown_module_count"] == 2
    assert not r["full_review_evidence_declared_complete"]


def test_explicit_empty_all_exports_are_zero_without_guessing(tmp_path):
    m = fixture(tmp_path)
    for name in ("fills", "funding", "cashflows", "adjustments", "risk_events"):
        mutate(m, name, lambda _: [])
    for name in ("contracts", "provenance"):
        mutate(m, name, lambda _: {})
    mutate(m, "positions", lambda rows: [{**row, "positions": []} for row in rows])
    mutate(
        m,
        "equity",
        lambda rows: [{**row, "equity": "1000", "wallet_balance": "1000", "unrealized_pnl": "0"} for row in rows],
    )
    r = ar.audit(m)
    assert r["status"] == "locally_reconciled"
    assert r["all_monetary_evidence_declared_complete"]
    assert set(r["known_components"].values()) == {"0"}
    assert r["fill_attribution"]["total"]["count"] == 0
    assert r["full_review_evidence_declared_complete"]


@pytest.mark.parametrize(
    "change",
    [
        "currency",
        "float",
        "duplicate_fill",
        "start_boundary",
        "after_end",
        "bool_ts",
        "duplicate_event",
        "wrong_sign",
        "null",
        "inverse_contract",
        "scope_path",
    ],
)
def test_invalid_or_ambiguous_evidence_is_rejected(tmp_path, change):
    m = fixture(tmp_path)
    if change == "currency":
        mutate(m, "fills", lambda rows: [{**rows[0], "feeCcy": "BTC"}, rows[1]])
    elif change == "float":
        mutate(m, "fills", lambda rows: [{**rows[0], "fee": -1.25}, rows[1]])
    elif change == "duplicate_fill":
        mutate(m, "fills", lambda rows: [*rows, rows[0]])
    elif change == "start_boundary":
        mutate(m, "funding", lambda rows: [{**rows[0], "ts_ms": START}])
    elif change == "after_end":
        mutate(m, "cashflows", lambda rows: [rows[0], {**rows[1], "ts_ms": END + 1}])
    elif change == "bool_ts":
        mutate(m, "fills", lambda rows: [{**rows[0], "ts": True}, rows[1]])
    elif change == "duplicate_event":
        mutate(m, "funding", lambda rows: [{**rows[0], "event_id": "flow-1"}])
    elif change == "wrong_sign":
        mutate(m, "cashflows", lambda rows: [{**rows[0], "amount": "-100"}, rows[1]])
    elif change == "null":
        p = json.loads(m.read_bytes())
        file = m.parent / p["inputs"]["funding"]["path"]
        file.write_bytes(b"null")
        p["inputs"]["funding"]["sha256"] = digest(b"null")
        m.write_bytes(encoded(p))
    elif change == "inverse_contract":
        mutate(m, "contracts", lambda obj: {k: {**v, "type": "inverse"} for k, v in obj.items()})
    else:
        p = json.loads(m.read_bytes())
        p["inputs"]["funding"]["path"] = "../outside.json"
        m.write_bytes(encoded(p))
    with pytest.raises(ValueError):
        ar.audit(m)


def test_partial_covers_actual_events_only(tmp_path):
    m = fixture(tmp_path)
    p = json.loads(m.read_bytes())
    p["inputs"]["funding"]["coverage"] = {"start_ms": START + 5000, "end_ms": END, "completeness": "partial"}
    m.write_bytes(encoded(p))
    with pytest.raises(ValueError, match="outside declared"):
        ar.audit(m)


def test_exact_small_decimal_and_rebate_not_binary_float(tmp_path):
    m = fixture(tmp_path)
    mutate(m, "fills", lambda rows: [{**rows[0], "fee": "0.00000001"}, {**rows[1], "fee": "-0.00000002"}])
    # Original fees -2 now -0.00000001: exact +1.99999999 wallet/equity difference.
    mutate(
        m, "equity", lambda rows: [rows[0], {**rows[1], "wallet_balance": "1097.99999999", "equity": "1112.99999999"}]
    )
    r = ar.audit(m)
    assert r["status"] == "locally_reconciled"
    assert r["known_components"]["signed_trading_fees"] == "-0.00000001"
    assert Decimal(r["differences"]["equity_delta_minus_known_components"]) == 0


def test_frozen_hash_and_output_refusal(tmp_path):
    m = fixture(tmp_path)
    out = tmp_path / "result.json"
    assert ar.run(m, out)["status"] == "locally_reconciled"
    p = json.loads(m.read_bytes())
    path = m.parent / p["inputs"]["funding"]["path"]
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA-256"):
        ar.run(m, out, verify=True)
    with pytest.raises(ValueError, match="SHA-256"):
        ar.audit(m)
