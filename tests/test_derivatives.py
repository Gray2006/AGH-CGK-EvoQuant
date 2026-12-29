import json
from copy import deepcopy
from decimal import Decimal as D

import pytest

from evoquant import derivatives as s
from evoquant.cli import main
from evoquant.desktop_service import reopen_swap, swap_experiment
from evoquant.report import encoded


@pytest.fixture
def scenario(tmp_path):
    return s.demo(tmp_path / "manifest.json")


def test_demo_full_reconciliation_and_frozen_choice(scenario):
    r = s.research(scenario)
    assert r["selection"]["factor"] == "momentum"
    assert len(r["training"]) == 3
    assert len(r["holdout"]) == 2
    for run in [x for t in r["training"] for x in t["runs"]] + r["holdout"]:
        assert run["reconciled"]
        assert sum(D(a["net"]) for a in run["attribution"].values()) == D(run["equity"]) - 10000
        assert run["fills"] == sum(x["kind"] == "fill" for x in run["events"])
        assert D(run["fees"]) == sum(D(x["fee"]) for x in run["events"] if x["kind"] == "fill")
        assert D(run["fees_over_initial_cash"]) == D(run["fees"]) / 10000
        assert all(e["at"].endswith(":00:00Z") for e in run["events"])
        for d in run["decisions"]:
            if d["decision"] == "entry":
                assert d["signal_available_at"] < d["at"]


def test_holdout_perturbed_does_not_change_training(scenario):
    r = s.research(scenario)
    other = deepcopy(scenario)
    for b in other["assets"][0]["bars"][60:]:
        for k in ("open", "high", "low", "close"):
            b[k] = str(D(b[k]) + 100)
    z = s.research(other)
    assert z["selection"] == r["selection"]
    assert z["training"] == r["training"]
    assert z["training_scope_sha256"] == r["training_scope_sha256"]
    assert z["input_sha256"] != r["input_sha256"]
    assert z["holdout"] != r["holdout"]


@pytest.mark.parametrize("kind", ["late", "missing", "duplicate", "funding", "ohlc", "currency", "nontick", "haltvol"])
def test_fail_closed_inputs(scenario, kind):
    data = deepcopy(scenario)
    b = data["assets"][0]["bars"][3]
    if kind == "late":
        b["available_at"] = data["assets"][0]["bars"][4]["open_at"]
    elif kind == "missing":
        data["assets"][0]["bars"].pop(3)
    elif kind == "duplicate":
        data["assets"][1]["bars"] = deepcopy(data["assets"][0]["bars"])
        data["assets"][1]["bars"][0]["open"] += ".00"  # normalized decimal spelling
    elif kind == "funding":
        del b["funding_rate"]
    elif kind == "ohlc":
        b["high"] = "0.01"
    elif kind == "currency":
        data["currency"] = "BTC"
    elif kind == "nontick":
        b["open"] = "100.001"
    else:
        b["tradable"] = False
    with pytest.raises(ValueError):
        s.research(data)


def test_one_book_long_short_funding_fee_and_partial_close(scenario):
    cfg, assets, *_ = s._load(scenario)
    book = s.Book(cfg, assets, D(1))
    a, b = assets[:2]
    book.fill(a.symbol, D(2), D(100), "t1", "entry", distance=D(1))
    book.fill(b.symbol, D(-3), D(120), "t1", "entry", distance=D(1))
    book.funding(a.symbol, D(".01"), D(102), "t2")
    book.funding(b.symbol, D(".01"), D(118), "t2")
    assert book.totals[a.symbol]["funding"] == D("-2.04")
    assert book.totals[b.symbol]["funding"] == D("3.54")
    net, notion, flat = book.close(b.symbol, D(118), "t3", "exit", D(1))
    assert not flat and net > 0 and notion > 0
    assert book.positions[b.symbol].qty == -2
    assert book.positions[b.symbol].margin == D(2) * book.positions[b.symbol].entry / cfg["leverage"]
    with pytest.raises(ValueError):
        book.fill(a.symbol, D(1), D(100), "t3", "entry")
    assert book.equity({a.symbol: D(102), b.symbol: D(118)}) == book.cash + book.unrealized(
        {a.symbol: D(102), b.symbol: D(118)}
    )


def test_sticky_drawdown_and_blocked_exit(scenario):
    raw = deepcopy(scenario)
    raw["catalog"] = [{"factor": "momentum", "lookback": 8}]
    cfg, assets, *_ = s._load(raw)
    # Force an adverse observed gap after the first entry; no intrabar claims.
    for b in raw["assets"][0]["bars"][10:]:
        for k in ("open", "high", "low", "close"):
            b[k] = str(D(b[k]) / 10).split(".")[0] + ".00"
    raw["config"]["max_drawdown"] = "0.01"
    raw["assets"][0]["bars"][10]["tradable"] = False
    raw["assets"][0]["bars"][10]["volume"] = "0"
    cfg, assets, *_ = s._load(raw)
    r = s._run(cfg, assets, ("momentum", 8), 1, 0, 60)
    assert r["halted"]
    assert any(d["decision"] == "blocked_exit" for d in r["decisions"])
    halted_at = next(c["at"] for c in r["curve"] if c["halted"])
    assert not any(e["kind"] == "fill" and e["reason"] == "entry" and e["at"] > halted_at for e in r["events"])
    assert r["reconciled"]


def test_no_eligible_selects_cash(scenario):
    raw = deepcopy(scenario)
    for a in raw["assets"]:
        for b in a["bars"]:
            b["volume"] = "0"
            b["tradable"] = False
    r = s.research(raw)
    assert r["selection"]["factor"] == "cash"
    assert all(x["fills"] == 0 and x["equity"] == "10000" for x in r["holdout"])


def test_cli_replay_and_tamper(tmp_path):
    inp, out = tmp_path / "input.json", tmp_path / "report.json"
    assert main(["swap-demo", "--out", str(inp)]) == 0
    assert main(["swap-research", "--manifest", str(inp), "--out", str(out)]) == 0
    assert main(["verify-swap", "--manifest", str(inp), "--report", str(out)]) == 0
    assert main(["swap-research", "--manifest", str(inp), "--out", str(out)]) != 0
    r = json.loads(out.read_bytes())
    r["holdout"][0]["fees"] = "0"
    out.write_bytes(encoded(r))
    assert main(["verify-swap", "--manifest", str(inp), "--report", str(out)]) != 0


def test_desktop_service_replay(tmp_path):
    x = swap_experiment(tmp_path, None)
    assert x["verified"]
    assert reopen_swap(x["path"]) == x


def test_optional_cgk_training_replay(tmp_path):
    pytest.importorskip("agh_cgk")
    import sqlite3

    from evoquant.derivatives_learning import learn

    a, b, db = (tmp_path / k for k in ("input.json", "report.json", "learning.sqlite"))
    s.demo(a)
    s.run_file(a, b)
    assert learn(a, b, db, 1)["new_receipts"] == 1
    assert learn(a, b, db, 6)["new_receipts"] == 2
    assert learn(a, b, db, 0)["total_receipts"] == 3
    raw = json.loads(a.read_bytes())
    raw["assets"][0]["bars"][-1]["funding_rate"] = "0.005"
    other, other_report = tmp_path / "other.json", tmp_path / "other-report.json"
    other.write_bytes(encoded(raw))
    s.run_file(other, other_report)
    assert learn(other, other_report, db, 6)["new_receipts"] == 0
    with sqlite3.connect(db) as d:
        d.execute("UPDATE attempts SET problem='unexpected'")
    with pytest.raises(ValueError):
        learn(a, b, db, 0)


def test_shadow_detects_missing_event_or_false_curve(scenario):
    cfg, assets, *_ = s._load(scenario)
    run = s._run(cfg, assets, ("momentum", 8), 1, 0, 60)
    events = deepcopy(run["events"])
    i = next(i for i, e in enumerate(events) if e["kind"] == "funding")
    events.pop(i)
    with pytest.raises(ValueError):
        s._audit_ledger(cfg, assets, D(1), events, run["curve"], 0, 60)
    curve = deepcopy(run["curve"])
    curve[-1]["equity"] = "0"
    with pytest.raises(ValueError):
        s._audit_ledger(cfg, assets, D(1), run["events"], curve, 0, 60)


def test_close_breach_not_same_close_and_pending_after_recovery(scenario):
    raw = deepcopy(scenario)
    raw["config"].update(
        gross_cap="2",
        asset_cap="1",
        risk_budget="0.05",
        leverage="3",
        maintenance="0.1",
        max_drawdown="0.5",
        turnover_cap="3",
    )
    # Catastrophic adverse mark at close on a short, then recover by next open.
    # This is deliberately artificial and tests the sticky maintenance event.
    b = raw["assets"][2]["bars"][10]
    b["close"] = "1000"
    b["high"] = "1000"
    configs, assets, *_ = s._load(raw)
    r = s._run(configs, assets, ("momentum", 8), 1, 0, 60)
    assert r["halted"]
    assert r["maintenance_breach_observations"] > 0
    assert any(e["reason"] == "maintenance" for e in r["events"] if e["kind"] == "fill")
    assert all(e["at"].endswith(":00:00Z") for e in r["events"])
    assert r["reconciled"]
