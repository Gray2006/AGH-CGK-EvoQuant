import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal

import pytest

from evoquant.portfolio_compose import compose, run_committed, verify_committed, write_compose_demo
from evoquant.report import digest, encoded


def test_compose_before_outcomes_and_first_result(tmp_path):
    plan = write_compose_demo(tmp_path / "inputs")
    bundle = tmp_path / "committed"
    x = compose(plan, bundle)
    assert x["status"] == "COMMITTED_BEFORE_OUTCOMES"
    assert not x["evaluation_accessed_for_returns"] and not (bundle / "result.json").exists()
    with sqlite3.connect(bundle / "commitment.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM first_result").fetchone() == (0,)
    assets = x["commitment"]["assets"]
    assert any(a["selected_candidates"] for a in assets)
    for a in assets:
        assert len(a["selected_candidates"]) <= 3
        assert sum(Decimal(s["weight"]) for s in a["sleeves"]) == 1
        assert len({tuple(v) for v in a["selected_atom_sets"]}) == len(a["selected_candidates"])
    key = x["commitment_sha256"]
    first = run_committed(bundle, key)
    second = run_committed(bundle, key)
    assert first["status"] == "FIRST_RESULT_COMMITTED" and second["status"] == "EXISTING_FIRST_RESULT"
    assert first["result_sha256"] == second["result_sha256"]
    assert first["report"]["portfolio"]["results"]["base"]["ledger_reconciled_sessions"] == 120
    assert verify_committed(bundle, key)
    (bundle / "result.json").unlink()
    assert run_committed(bundle, key)["result_sha256"] == first["result_sha256"]
    assert verify_committed(bundle, key)


def test_commitment_does_not_run_evaluation(tmp_path, monkeypatch):
    import evoquant.portfolio_compose as module

    p = write_compose_demo(tmp_path / "inputs")

    def fail(_):
        raise AssertionError("evaluation returns accessed before commitment")

    monkeypatch.setattr(module, "portfolio_report", fail)
    assert compose(p, tmp_path / "bundle")["status"] == "COMMITTED_BEFORE_OUTCOMES"


@pytest.mark.parametrize("kind", ["evaluation", "report", "configuration", "dates"])
def test_invalid_training_or_later_panel_rejected(tmp_path, kind):
    p = write_compose_demo(tmp_path / "inputs")
    plan = json.loads(p.read_bytes())
    a = plan["assets"][0]
    if kind == "evaluation":
        (p.parent / a["evaluation_csv"]).write_text("tampered")
    elif kind == "report":
        report_path = p.parent / a["mining_report"]
        obj = json.loads(report_path.read_bytes())
        obj["eligible_ranking"].reverse()
        # Even recomputed outer hash can't make a tampered training result valid.
        report_path.write_bytes(encoded(obj))
        a["mining_report_sha256"] = digest(report_path.read_bytes())
    elif kind == "configuration":
        plan["config"]["initial_cash"] = "20000"
    else:
        a["evaluation_csv"] = a["training_csv"]
        a["evaluation_sha256"] = a["training_sha256"]
    p.write_bytes(encoded(plan))
    with pytest.raises(ValueError):
        compose(p, tmp_path / "bundle")


def test_reject_switching_frozen_portfolio_and_wrong_digest(tmp_path):
    p = write_compose_demo(tmp_path / "inputs")
    b = tmp_path / "bundle"
    c = compose(p, b)
    key = c["commitment_sha256"]
    with pytest.raises(ValueError, match="digest"):
        run_committed(b, "0" * 64)
    manifest = b / "portfolio.json"
    original = json.loads(manifest.read_bytes())
    altered = deepcopy(original)
    altered["rebalance_every"] = 1
    manifest.write_bytes(encoded(altered))
    with pytest.raises(ValueError, match="differs"):
        run_committed(b, key)
    manifest.write_bytes(encoded(original))
    file = b / original["assets"][0]["csv"]
    file.write_text("changed")
    with pytest.raises(ValueError):
        run_committed(b, key)


def test_concurrent_first_result_only_one(tmp_path):
    p = write_compose_demo(tmp_path / "inputs")
    b = tmp_path / "bundle"
    key = compose(p, b)["commitment_sha256"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, c = [f.result() for f in [pool.submit(run_committed, b, key), pool.submit(run_committed, b, key)]]
    assert {a["status"], c["status"]} == {"FIRST_RESULT_COMMITTED", "EXISTING_FIRST_RESULT"}
    assert a["result_sha256"] == c["result_sha256"]


def test_cash_sleeve_when_no_training_candidate(tmp_path):

    from evoquant.data import load
    from evoquant.engine import Config
    from evoquant.factor_mining import default_mining_catalog, mine
    from evoquant.strategy_research import write_report

    plan_path = write_compose_demo(tmp_path / "inputs")
    plan = json.loads(plan_path.read_bytes())
    asset = plan["assets"][0]
    training = plan_path.parent / asset["training_csv"]
    rows = training.read_text().splitlines()
    # Constant close makes trend/momentum inactive; an oscillator-only rule might trade
    # but nonnegative gate after positive cost fails.
    raw = ("\n".join([rows[0], *[f"{line.split(',')[0]},100,100,100000,1" for line in rows[1:]]]) + "\n").encode()
    training.write_bytes(raw)
    asset["training_sha256"] = digest(raw)
    report = mine(load(training), default_mining_catalog(), Config(**plan["config"]))
    assert not report["eligible_ranking"]
    path = plan_path.parent / asset["mining_report"]
    path.unlink()
    write_report(path, report)
    asset["mining_report_sha256"] = digest(path.read_bytes())
    plan_path.write_bytes(encoded(plan))
    c = compose(plan_path, tmp_path / "bundle")
    a = next(x for x in c["commitment"]["assets"] if x["symbol"] == asset["symbol"])
    assert a["cash_only"] and a["sleeves"][0]["spec"]["expression"] == "close < 0"


def test_desktop_composition_and_cli_reopen(tmp_path):
    from evoquant.desktop_service import compose_portfolio_experiment, reopen_composed_portfolio, run_composed_portfolio

    result = compose_portfolio_experiment(tmp_path, None)
    assert result["verified"] and result["report"] is None
    opened = reopen_composed_portfolio(result["path"])
    assert opened["report"] is None
    first = run_composed_portfolio(result["path"])
    assert first["report"]["local_first_result"] and first["verified"]
    assert run_composed_portfolio(result["path"])["receipt"]["status"] == "EXISTING_FIRST_RESULT"
    assert reopen_composed_portfolio(result["path"])["report"] == first["report"]


def test_deleted_first_result_cannot_be_recomputed(tmp_path):
    p = write_compose_demo(tmp_path / "inputs")
    b = tmp_path / "bundle"
    key = compose(p, b)["commitment_sha256"]
    run_committed(b, key)
    with sqlite3.connect(b / "commitment.sqlite") as db:
        db.execute("DELETE FROM first_result")
    with pytest.raises(ValueError, match="missing"):
        run_committed(b, key)


def test_changed_manifest_during_calculation_refuses_receipt(tmp_path, monkeypatch):
    import evoquant.portfolio_compose as module

    p = write_compose_demo(tmp_path / "inputs")
    b = tmp_path / "bundle"
    key = compose(p, b)["commitment_sha256"]
    original = module.portfolio_report

    def changed(path):
        result = original(path)
        result["manifest_sha256"] = "0" * 64
        return result

    monkeypatch.setattr(module, "portfolio_report", changed)
    with pytest.raises(ValueError, match="changed"):
        run_committed(b, key)
    with sqlite3.connect(b / "commitment.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM first_result").fetchone() == (0,)
