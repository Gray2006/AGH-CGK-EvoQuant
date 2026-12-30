import json
from decimal import Decimal as D

from test_market_scan import fixture

from evoquant import market_scan as ms
from evoquant import persistent_portfolio as p
from evoquant.cli import main
from evoquant.report import encoded

DAYS = ["2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]
SYMS = [str(600001 + i) for i in range(5)]


def _panel():
    roster = {day: {s: ("A" if i < 3 else "B", "normal") for i, s in enumerate(SYMS)} for day in DAYS}
    data = {day: {s: ms.Bar(10.0, 10.5, 9.5, 10.0, 10000.0, 100000.0, 11.0) for s in SYMS} for day in DAYS}
    return roster, data


def test_shared_cash_caps_reserve_and_t1():
    roster, data = _panel()
    r = p._replay(DAYS, roster, data, {DAYS[0]: SYMS}, 1)
    day = r["timeline"][0]
    buys = [e for e in day["events"] if e["action"] == "buy"]
    assert len(buys) == 5 and D(day["cash"]) >= D(20000)
    spent = sum(D(x["price"]) * x["quantity"] + D(x["fee"]) for x in buys)
    assert D(day["cash"]) + spent == p.START
    assert all(D(x["price"]) * x["quantity"] + D(x["fee"]) <= p.START * p.SYMBOL_CAP for x in buys)
    assert (
        sum(D(x["price"]) * x["quantity"] + D(x["fee"]) for x in buys if x["sector"] == "A") <= p.START * p.SECTOR_CAP
    )
    assert all(e["action"] != "sell" for e in day["events"])
    sells = [e for e in r["timeline"][1]["events"] if e["action"] == "sell"]
    assert len(sells) == len(buys) and all(e["entry_date"] == DAYS[1] for e in sells)
    assert r["fully_liquidated"] and not r["ending_positions"] and r["realized_return_if_flat"] < 0
    stress = p._replay(DAYS, roster, data, {DAYS[0]: SYMS}, 2)
    assert stress["realized_return_if_flat"] < r["realized_return_if_flat"]


def test_locked_limit_carry_and_no_new_buys_until_exit():
    roster, data = _panel()
    s = SYMS[0]
    data[DAYS[2]][s] = ms.Bar(9.0, 9.0, 9.0, 9.0, 1000.0, 9000.0, 11.0)
    data[DAYS[3]][s] = ms.Bar(9.5, 9.8, 9.4, 9.5, 1000.0, 9500.0, 9.9)
    data[DAYS[4]][s] = ms.Bar(9.5, 10.0, 9.4, 9.5, 1000.0, 9500.0, 10.45)
    r = p._replay(DAYS, roster, data, {DAYS[0]: [s], DAYS[1]: [SYMS[1]], DAYS[2]: [SYMS[2]]}, 1)
    second = r["timeline"][1]
    assert any(e["reason"] == "exit_lower_limit_block" for e in second["events"])
    assert any(e["reason"] == "unresolved_previous_exit" for e in second["events"])
    assert len(second["positions"]) == 1 and second["positions"][0]["entry_date"] == DAYS[1]
    third = r["timeline"][2]
    assert third["events"][0]["action"] == "sell" and third["events"][0]["symbol"] == s
    assert third["events"][1]["action"] == "buy"
    assert r["fully_liquidated"]


def test_missing_price_quarantines_quantity_and_no_fabricated_equity():
    roster, data = _panel()
    s = SYMS[0]
    data[DAYS[2]].pop(s)
    roster[DAYS[2]][s] = ("A", "suspended")
    r = p._replay(DAYS, roster, data, {DAYS[0]: [s], DAYS[2]: [SYMS[1]], DAYS[3]: [SYMS[2]]}, 1)
    assert r["counts"]["buy"] == 1 and r["counts"]["sell"] == 0
    assert r["ending_positions"][0]["quantity_untrusted"] is True
    assert r["observed_ending_equity"] is None and r["realized_return_if_flat"] is None
    assert r["ending_positions"][0]["observed_close_value"] is None
    assert r["counts"]["hold_locked"] == 3


def test_calibration_only_no_holdout_leak_or_sample_approval():
    cfg = {"dataset_kind": "declared_full"}
    record = {"decision_date": DAYS[0], "model_top5": [{"symbol": SYMS[0]}]}
    r = {
        "weights": {"intercept": 0},
        "summaries": {"calibration": {"pass": True}},
        "policy_gate_pass": False,
        "records": {"holdout": [record]},
    }
    assert p._plan(cfg, r) == (True, [], {DAYS[0]: [SYMS[0]]})
    r["policy_gate_pass"] = True
    assert p._plan(cfg, r) == (True, [], {DAYS[0]: [SYMS[0]]})
    r["summaries"]["calibration"]["pass"] = False
    assert p._plan(cfg, r) == (False, ["calibration_failed"], {DAYS[0]: []})
    r["summaries"]["calibration"]["pass"] = True
    cfg["dataset_kind"] = "synthetic"
    assert p._plan(cfg, r) == (False, ["not_declared_full"], {DAYS[0]: []})


def test_cli_exact_and_sample_stays_cash(tmp_path):
    cfg, a, b = fixture(n=45, count=20, kind="sample")
    m, r, s, o = [tmp_path / x for x in ("m.json", "r.csv", "b.csv", "o.json")]
    m.write_text(json.dumps(cfg))
    r.write_bytes(a)
    s.write_bytes(b)
    cmd = ["persistent-portfolio", "--manifest", str(m), "--roster", str(r), "--bars", str(s)]
    assert main([*cmd, "--out", str(o)]) == 0
    report = json.loads(o.read_bytes())
    assert (
        not report["pre_holdout_calibration_approval"]
        and not report["noncash_proxy_observed"]
        and not report["research_performance_gate"]
    )
    assert all(v["counts"]["buy"] == 0 and v["ending_cash"] == "100000.00" for v in report["variants"].values())
    assert main([*cmd, "--verify", str(o)]) == 0
    report["pre_holdout_calibration_approval"] = True
    o.write_bytes(encoded(report))
    assert main([*cmd, "--verify", str(o)]) == 2
