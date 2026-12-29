"""Actual single-window bridge contracts; no paid services or online market data."""

from evoquant import desktop_service as svc
from evoquant import updates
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
        return updates.UpdateResult("current", "v0.8.0", updates.RELEASES_URL + "/tag/v0.8.0", True)

    monkeypatch.setattr(updates, "fetch_update", fetch)
    assert not b.tool_catalog()["updates"]["automatic"]
    assert b.startup_update()["status"] == "skipped" and not called
    assert b.run_action("update-config", {"automatic": "开启"})["ok"]
    assert b.startup_update()["status"] == "current" and called == ["0.8.0"]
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
