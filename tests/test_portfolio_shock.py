import json
from copy import deepcopy
from decimal import Decimal as D

import pytest

from evoquant import portfolio_shock as ps
from evoquant.portfolio import portfolio_report, write_demo
from evoquant.report import encoded


def test_exact_shock_cash_concentration_and_equity_reconciliation():
    row = {"date": "2027-01-04", "positions": {"a": 30, "b": 30}, "cash_minor": 4000, "equity_minor": 10000}
    result = ps._shock_day(row, {"a": 100, "b": 100}, {"a": D(1), "b": D(0)}, 11000, D("0.8"), D("0.4"))
    assert result["shocked_equity_minor"] == 7000 and result["baseline_cash_minor"] == 4000
    assert (
        D(result["immediate_loss"]) == D("0.3") and D(result["drawdown_from_unshocked_high_water"]) == D(4000) / 11000
    )
    assert result["stressed_cap_breach"]  # Remaining asset becomes overweight despite no new buy.
    assert row["positions"] == {"a": 30, "b": 30}
    with pytest.raises(ValueError, match="reconciliation"):
        ps._shock_day({**row, "equity_minor": 9999}, {"a": 100, "b": 100}, {"a": D(0), "b": D(0)}, 11000, D(1), D(1))


def test_replayed_scenario_does_not_modify_baseline_or_legacy_report(tmp_path):
    manifest = write_demo(tmp_path / "demo")
    plan = ps.default_plan(manifest)
    plan["scenarios"].append(
        {
            "id": "zero-control",
            "haircuts": {a: "0" for a in plan["scenarios"][0]["haircuts"]},
            "loss_limit": "0.1",
            "drawdown_limit": "0.9",
        }
    )
    raw = manifest.read_bytes()
    result = ps.audit(manifest, plan)
    old = portfolio_report(manifest)
    assert result["schema"] == ps.REPORT and not result["automatic_deployment"]
    for key, variant in result["results"].items():
        assert variant["baseline_metrics"] == old["results"][key]["metrics"]
        control = variant["scenarios"]["zero-control"]
        assert D(control["worst_loss_witness"]["immediate_loss"]) == 0
        mild = variant["scenarios"]["all-down-10"]
        severe = variant["scenarios"]["all-down-25"]
        assert D(severe["worst_loss_witness"]["immediate_loss"]) >= D(mild["worst_loss_witness"]["immediate_loss"])
        witness = severe["worst_loss_witness"]
        assert witness["shocked_equity_minor"] == witness["baseline_cash_minor"] + sum(
            witness["shocked_values_minor"].values()
        )
    assert manifest.read_bytes() == raw and ps.verify(manifest, plan, result)
    tampered = deepcopy(result)
    tampered["results"]["base"]["scenarios"]["all-down-10"]["status"] = "guaranteed_safe"
    assert not ps.verify(manifest, plan, tampered)


def test_plan_binds_all_assets_and_unique_scenarios(tmp_path):
    manifest = write_demo(tmp_path / "demo")
    plan = ps.default_plan(manifest)
    for mutation in (
        lambda p: p.update(portfolio_manifest_sha256="0" * 64),
        lambda p: p["scenarios"][0]["haircuts"].pop("DEMO0"),
        lambda p: p["scenarios"].append(deepcopy(p["scenarios"][0])),
        lambda p: p["scenarios"][0]["haircuts"].update(DEMO0="1.1"),
        lambda p: p["scenarios"][0].update(loss_limit="0"),
    ):
        altered = deepcopy(plan)
        mutation(altered)
        with pytest.raises(ValueError):
            ps.audit(manifest, altered)


def test_cli_exact_recompute_and_no_overwrite(tmp_path, capsys):
    manifest = write_demo(tmp_path / "demo")
    plan = tmp_path / "plan.json"
    plan.write_bytes(encoded(ps.default_plan(manifest)))
    out = tmp_path / "report.json"
    args = ["--manifest", str(manifest), "--plan", str(plan)]
    assert ps.main(args + ["--out", str(out)]) == 0
    assert json.loads(out.read_bytes())["schema"] == ps.REPORT
    assert ps.main(args + ["--verify", str(out)]) == 0 and "VERIFIED" in capsys.readouterr().out
    prior = out.read_bytes()
    with pytest.raises(SystemExit):
        ps.main(args + ["--out", str(out)])
    assert out.read_bytes() == prior


def test_cash_only_is_no_exposure_not_a_strategy_pass(tmp_path):
    p = write_demo(tmp_path / "demo")
    m = json.loads(p.read_bytes())
    m["allocation_mode"] = "fixed"
    for asset in m["assets"]:
        asset["weight"] = "0"
    p.write_bytes(encoded(m))
    result = ps.audit(p, ps.default_plan(p))["results"]["base"]["scenarios"]["all-down-25"]
    assert result["status"] == "no_exposure" and not result["exposed_sessions"]


def test_shared_workbench_shock_uses_existing_owned_run(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from test_online import client, wait_job

    from evoquant import online
    from evoquant.studio2 import Studio2

    desktop = Studio2(tmp_path / "desktop")
    initial = desktop.run_action("portfolio", {})
    assert initial["ok"], initial
    run = initial["result"]["data"]["path"]
    original = (tmp_path / "desktop" / run / "report.json").read_bytes()
    assert not desktop.run_action("portfolio-shock", {"run": "../outside"})["ok"]
    first = desktop.run_action("portfolio-shock", {"run": run})
    assert first["ok"], first
    assert len(first["result"]["rows"]) == 8 and not first["result"]["data"]["report"]["automatic_promotion"]
    artifact = tmp_path / "desktop" / "studio2-managed" / first["result"]["data"]["path"]
    verify_token = desktop._tools._register_selection("portfolio-shock", "shock_report", artifact)["token"]
    assert desktop.run_action("portfolio-shock", {"run": run, "shock_report": verify_token})["result"]["data"][
        "verified"
    ]
    assert (tmp_path / "desktop" / run / "report.json").read_bytes() == original
    host = tmp_path / "host"
    online.initialize(host)
    auth = {"Authorization": "Bearer " + (host / "owner.token").read_text().strip()}
    with client(online.create_app(host)) as c:
        req = {"request_id": "a" * 32, "action": "portfolio", "values": {}}
        result = c.post("/api/v1/jobs", headers=auth, json=req)
        assert result.status_code == 200, result.text
        job = wait_job(c, result.json()["id"], auth)
        assert job["status"] == "succeeded", job
        run = job["result"]["data"]["path"]
        req = {"request_id": "b" * 32, "action": "portfolio-shock", "values": {"run": run}}
        result = c.post("/api/v1/jobs", headers=auth, json=req)
        assert result.status_code == 200, result.text
        ident = result.json()["id"]
        job = wait_job(c, ident, auth)
        assert job["status"] == "succeeded", job
        assert len(job["result"]["rows"]) == 8 and not job["result"]["receipt"]["live_market_prediction"]
        assert c.get(f"/api/v1/jobs/{ident}/artifact").status_code == 401
        assert c.get(f"/api/v1/jobs/{ident}/artifact", headers=auth).content == artifact.read_bytes()
