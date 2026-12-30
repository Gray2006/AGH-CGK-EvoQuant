"""Actual single-window bridge contracts; no paid services or online market data."""

from evoquant import __version__, updates
from evoquant import desktop_service as svc
from evoquant.report import encoded
from evoquant.studio2 import Studio2
from evoquant.studio2_tools import ACTIONS


def test_major_real_workbench_actions(tmp_path):
    b = Studio2(tmp_path)
    assert len(ACTIONS) >= 40
    assert len({a.tool for a in ACTIONS.values()}) == 15
    for action in (
        "preview",
        "backtest",
        "rolling",
        "transfer",
        "portfolio",
        "strategy-one",
        "vps-spot",
        "vps-audit",
        "swap",
        "paper-create",
        "paper-status",
    ):
        result = b.run_action(action, {})
        assert result["ok"], (action, result)
        assert result["action"] == action and result["tool"] == ACTIONS[action].tool
        if action in {"backtest", "rolling", "transfer", "portfolio", "strategy-one", "vps-spot", "vps-audit", "swap"}:
            assert result["result"]["data"]["verified"] is True
    assert "GENERIC" in b.state()["snapshots"] and "PORTFOLIO" in b.state()["snapshots"]
    run = b.state()["snapshots"]["GENERIC"]["run"]
    result = b.run_action("replay", {"run": run})
    assert result["ok"] and result["result"]["data"]["verified"] is True
    curves = result["result"]["curves"]
    assert (
        curves
        and curves[0]["points"][-1]["equity"]
        == svc.reopen(tmp_path / run)["results"][curves[0]["name"]]["curve"][-1]["equity"]
    )
    out = b.run_action("export-fills", {"run": run})
    assert out["ok"] and (tmp_path / "studio2-managed" / out["result"]["data"]["path"]).is_file()
    assert not b.native("paper")["ok"]


def test_picker_token_binding_mutation_and_unknowns(tmp_path):
    b = Studio2(tmp_path / "work")
    p = tmp_path / "user.csv"
    from evoquant.data import synthetic

    p.write_bytes(synthetic().raw)
    assert not b.run_action("preview", {"csv": str(p)})["ok"]
    t = b._tools._register_selection("preview", "csv", p)["token"]
    assert b.run_action("preview", {"csv": t})["ok"]
    assert b.run_action("backtest", {"csv": t})["ok"]  # explicit same-role reuse
    assert not b.run_action("preview", {"profile": t})["ok"]
    assert not b.run_action("unknown", {})["ok"]
    assert not b.run_action("backtest", {"lookback": "999"})["ok"]
    assert not b.run_action("preview", {"x": "anything"})["ok"]
    p.write_bytes(p.read_bytes() + b"\n")
    assert not b.run_action("preview", {"csv": t})["ok"]
    assert not b.run_action("paper-create", {"alias": "../external"})["ok"]
    assert not b.run_action("replay", {"run": "../external"})["ok"]
    assert not b.choose_file("preview", "csv")["ok"]  # no actual native window, no minted token


def test_batch_resume_and_explicit_fixture(tmp_path):
    b = Studio2(tmp_path / "work")
    fixture = tmp_path / "fixture"
    svc.invoke("vps-reference-demo", "--out", fixture)
    manifest = fixture / "batch.json"
    manifest.write_bytes(
        encoded(
            {
                "schema": "evoquant.vps-batch/1",
                "tasks": [{"id": "spot", "kind": "spot", "history": "history.json", "plan": "plan.json"}],
            }
        )
    )
    token = b._tools._register_selection("batch-create", "manifest", manifest)["token"]
    assert b.run_action("batch-create", {"manifest": token})["ok"]
    first = b.run_action("batch-run", {"max_tasks": "1"})
    assert first["ok"] and first["result"]["data"]["counts"]["completed"] == 1
    second = b.run_action("batch-status", {})
    assert second["ok"] and second["result"]["data"]["counts"] == first["result"]["data"]["counts"]
    assert b.run_action("batch-export", {"task": "spot"})["ok"]


def test_offline_default_and_explicit_no_network_fixture(tmp_path, monkeypatch):
    b = Studio2(tmp_path)
    called = []

    def fetch(version):
        called.append(version)
        return updates.UpdateResult("current", f"v{version}", updates.RELEASES_URL + f"/tag/v{version}", True)

    monkeypatch.setattr(updates, "fetch_update", fetch)
    assert not b.tool_catalog()["updates"]["automatic"]
    assert b.startup_update()["status"] == "skipped" and not called
    assert b.run_action("update-config", {"automatic": "开启"})["ok"]
    assert b.startup_update()["status"] == "current" and called == [__version__]
    assert b.startup_update()["status"] == "skipped"
    assert b.run_action("update-check", {})["ok"] and len(called) == 2
    assert b.run_action("update-config", {"automatic": "关闭"})["ok"]
    observed = []

    def invoke(*args, **kwargs):
        observed.append(args)
        return {"status": "fixture-not-live", "stream": "okx|CRYPTO_SPOT|BTC-USDT"}

    monkeypatch.setattr(svc, "invoke", invoke)
    assert not b.run_action("quote-poll", {"instrument": "https://evil.invalid"})["ok"]
    assert b.run_action("quote-poll", {})["ok"]
    assert observed[0][0] == "live-poll" and observed[0][-2:] == ("--count", 1)


def test_unified_optional_actual_cgk_resume(tmp_path):
    import pytest

    pytest.importorskip("agh_cgk")
    b = Studio2(tmp_path)
    first = b.run_action("learn", {"budget": "2"})
    assert first["ok"] and first["result"]["data"]["report"]["new_training_backtests"] == 2
    assert first["result"]["data"]["report"]["model_calls"] == 0
    second = b.run_action("learn", {"budget": "0"})
    assert second["ok"] and second["result"]["data"]["report"]["new_training_backtests"] == 0
    assert second["result"]["data"]["report"]["model_calls"] == 0


def test_data_quality_audit_is_advanced_local_and_replayable(tmp_path):
    from test_data_quality import fixture

    b = Studio2(tmp_path / "work")
    path = fixture(tmp_path / "inputs")
    assert ACTIONS["data-audit"].advanced and ACTIONS["data-audit"].tool == "data"
    token = b._tools._register_selection("data-audit", "audit_manifest", path)["token"]
    result = b.run_action("data-audit", {"audit_manifest": token})
    assert result["ok"] and result["result"]["data"]["eligible_for_generic_portfolio"] is True
    assert len(result["result"]["rows"]) == 2
    report = tmp_path / "work" / "studio2-managed" / result["result"]["data"]["path"]
    rt = b._tools._register_selection("data-audit", "audit_report", report)["token"]
    replay = b.run_action("data-audit", {"audit_manifest": token, "audit_report": rt})
    assert replay["ok"] and replay["result"]["data"]["verified"] is True
    # Legal but incompatible input is an audit result, not a passed research gate.
    import json

    obj = json.loads(path.read_bytes())
    obj["currency"] = "EUR"
    path.write_text(json.dumps(obj), encoding="utf-8")
    token2 = b._tools._register_selection("data-audit", "audit_manifest", path)["token"]
    blocked = b.run_action("data-audit", {"audit_manifest": token2})
    assert blocked["ok"] and blocked["result"]["data"]["status"] == "blocked"
    assert blocked["result"]["data"]["eligible_for_generic_portfolio"] is False


def test_verified_curve_bounds_and_exact_extrema():
    from evoquant.studio2_tools import verified_curve_series

    curve = [{"date": f"point-{i}", "equity_minor": i * 100} for i in range(1000)]
    curve[41]["equity_minor"] = -12345
    curve[49]["equity_minor"] = 987654
    report = {"verified": True, "report": {"results": {"base": {"curve": curve}}}}
    chart = verified_curve_series(report)[0]
    by_index = {p["index"]: p for p in chart["points"]}
    assert len(by_index) <= 240 and chart["total"] == 1000
    assert {0, 41, 49, 999} <= set(by_index)
    assert chart["low"] == "-123.45" and chart["high"] == "9876.54"
    assert by_index[41]["y"] == 0 and by_index[49]["y"] == 1000
    assert by_index[0]["x"] == 0 and by_index[999]["x"] == 1000
    assert by_index[49]["at"] == "point-49"
    assert verified_curve_series({**report, "verified": False}) == []
    curve[33]["equity_minor"] = "NaN"
    assert verified_curve_series(report) == []


def test_vps_account_reconciliation_in_existing_workspace(tmp_path):
    import json
    from pathlib import Path

    from evoquant.account_reconcile import demo

    manifest = Path(demo(tmp_path / "input")["manifest"])
    b = Studio2(tmp_path / "work")
    assert ACTIONS["vps-reconcile"].tool == "vps" and ACTIONS["vps-reconcile"].advanced
    assert not b.run_action("vps-reconcile", {"account_manifest": str(manifest)})["ok"]
    t = b._tools._register_selection("vps-reconcile", "account_manifest", manifest)["token"]
    result = b.run_action("vps-reconcile", {"account_manifest": t})
    assert result["ok"], result
    payload = result["result"]
    assert payload["data"]["verified"] is True and payload["data"]["status"] == "locally_reconciled"
    assert payload["data"]["report"]["equity_change"] == "111"
    assert payload["data"]["report"]["account_reconstruction_certified"] is False
    assert any(r["项目"] == "外部净资金流" and r["金额（USDT）"] == "80" for r in payload["rows"])
    saved = tmp_path / "work" / "studio2-managed" / payload["data"]["path"]
    original = saved.read_bytes()
    report_token = b._tools._register_selection("vps-reconcile", "account_report", saved)["token"]
    replay = b.run_action("vps-reconcile", {"account_manifest": t, "account_report": report_token})
    assert replay["ok"] and saved.read_bytes() == original
    # Missing funding is not zero; it makes the overall conclusion insufficient.
    partial = json.loads(manifest.read_bytes())
    del partial["inputs"]["funding"]
    manifest.write_bytes(encoded(partial))
    t = b._tools._register_selection("vps-reconcile", "account_manifest", manifest)["token"]
    result = b.run_action("vps-reconcile", {"account_manifest": t})
    assert result["ok"] and result["result"]["data"]["status"] == "insufficient_evidence"
    assert not result["result"]["data"]["all_monetary_evidence_declared_complete"]
    assert "证据不足" in result["result"]["data"]["对账结论"]
    assert not b.run_action("vps-reconcile", {"account_manifest": t, "account_report": report_token})["ok"]
    assert saved.read_bytes() == original


def test_family_training_gate_mode_keeps_old_journal_and_no_private_source(tmp_path):
    import pytest

    pytest.importorskip("agh_cgk")
    b = Studio2(tmp_path)
    assert ACTIONS["learn-family"].advanced and ACTIONS["learn-family"].tool == "strategy"
    family = b.run_action("strategy-family", {})
    assert family["ok"], family
    origin = family["result"]["data"]["path"]
    old = b.run_action("learn-family", {"run": origin, "budget": "1"})
    assert old["ok"] and old["result"]["data"]["report"]["schema"] == "evoquant.factor-learning/1"
    old_db = tmp_path / "factor-training.sqlite"
    raw = old_db.read_bytes()
    mode = {"run": origin, "learn_mode": "人工数据训练失败诊断"}
    first = b.run_action("learn-family", {**mode, "budget": "3"})
    assert first["ok"], first
    report = first["result"]["data"]["report"]
    assert report["new_gate_receipts"] == 3 and not report["heldout_results_ingested"]
    assert not report["generalization_verified"] and report["model_calls"] == 0
    assert len(first["result"]["rows"]) == 3
    journal = tmp_path / "studio2-managed" / first["result"]["data"]["path"]
    data = journal.read_bytes()
    after = Studio2(tmp_path).run_action("learn-family", {**mode, "budget": "0"})
    assert after["ok"] and after["result"]["data"]["report"]["new_gate_receipts"] == 0
    assert journal.read_bytes() == data and old_db.read_bytes() == raw
    # Mutating source declaration rejects before any journal change.
    import json

    p = tmp_path / origin / "report.json"
    changed = json.loads(p.read_bytes())
    changed["source"] = "user_csv"
    p.write_bytes(encoded(changed))
    assert not b.run_action("learn-family", {**mode, "budget": "1"})["ok"]
    assert journal.read_bytes() == data and old_db.read_bytes() == raw


def test_shared_decision_study_and_cgk_receipt(tmp_path):
    b = Studio2(tmp_path)
    first = b.run_action("decision-study", {})
    assert first["ok"], first
    report = first["result"]["data"]["path"]
    assert report.startswith("decision-") and first["result"]["data"]["verified"]
    assert first["result"]["rows"] and first["result"]["rows"][0]["研究门槛"] != "正式批准"
    again = b.run_action("replay", {"run": report})
    assert again["ok"] and again["result"]["data"]["path"] == report
    import pytest

    pytest.importorskip("agh_cgk")
    learned = b.run_action("decision-learn", {"run": report, "budget": "2"})
    assert learned["ok"] and learned["result"]["data"]["new_training_receipts"] == 2
    audited = Studio2(tmp_path).run_action("decision-learn", {"run": report, "budget": "0"})
    assert audited["ok"] and audited["result"]["data"]["new_training_receipts"] == 0
    assert not audited["result"]["data"]["holdout_ingested"]
