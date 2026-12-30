import json
from copy import deepcopy
from decimal import Decimal as D

from test_market_scan import fixture

from evoquant import market_scan as ms
from evoquant import ranked_cohort_replay as r
from evoquant.cli import main
from evoquant.report import encoded

DAYS = ["2025-01-03", "2025-01-06", "2025-01-07"]
SYMBOL = "600001"


def panel():
    states = {d: {SYMBOL: ("industry", "normal")} for d in DAYS}
    data = {
        DAYS[0]: {SYMBOL: ms.Bar(10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0, 11.0)},
        DAYS[1]: {SYMBOL: ms.Bar(10.0, 11.0, 9.0, 10.5, 1000.0, 10000.0, 11.0)},
        DAYS[2]: {SYMBOL: ms.Bar(11.0, 11.55, 10.0, 11.0, 1000.0, 10000.0, 11.55)},
    }
    return states, data


def test_exact_cash_lot_fees_and_t1_open_not_close():
    roster, data = panel()
    v = r._slot(SYMBOL, *DAYS, roster, data, 1)
    assert v["status"] == "closed" and v["quantity"] == 1900
    assert v["buy_price"] == "10.01" and v["sell_price"] == "10.98"
    assert v["cash_after_buy"] == "975.29"
    assert v["buy_fee"] == "5.71" and v["sell_fee"] == "16.69"
    assert v["net_end_cash"] == "21820.60" and v["net_pnl"] == "1820.60"
    assert v["unresolved_shares"] == 0
    stress = r._slot(SYMBOL, *DAYS, roster, data, 2)
    assert D(stress["net_pnl"]) < D(v["net_pnl"])
    # The outcome of the exit day, other than the observed opening, cannot change the exit proxy.
    data[DAYS[2]][SYMBOL] = ms.Bar(11.0, 11.55, 9.45, 9.45, 500.0, 1000.0, 11.55)
    assert r._slot(SYMBOL, *DAYS, roster, data, 1) == v


def test_limit_blocks_missing_and_suspension_are_not_fake_liquidation():
    roster, data = panel()
    upper_locked = deepcopy(data)
    upper_locked[DAYS[1]][SYMBOL] = ms.Bar(11.0, 11.0, 11.0, 11.0, 100.0, 1100.0, 11.0)
    v = r._slot(SYMBOL, *DAYS, roster, upper_locked, 1)
    assert v["status"] == "cash" and v["reason"] == "entry_upper_limit_block"
    lower_locked = deepcopy(data)
    lower_locked[DAYS[2]][SYMBOL] = ms.Bar(9.45, 9.45, 9.45, 9.45, 100.0, 945.0, 11.55)
    v = r._slot(SYMBOL, *DAYS, roster, lower_locked, 1)
    assert v["status"] == "unresolved" and v["unresolved_shares"] == 1900
    assert v["net_pnl"] is None and v["net_end_cash"] is None
    missing = deepcopy(data)
    missing[DAYS[1]].clear()
    assert r._slot(SYMBOL, *DAYS, roster, missing, 1)["net_pnl"] is None
    roster[DAYS[1]][SYMBOL] = ("industry", "suspended")
    assert r._slot(SYMBOL, *DAYS, roster, missing, 1)["status"] == "cash"
    roster[DAYS[1]][SYMBOL] = ("industry", "normal")
    roster[DAYS[2]][SYMBOL] = ("industry", "suspended")
    v = r._slot(SYMBOL, *DAYS, roster, data, 1)
    assert v["unresolved_shares"] == 1900 and v["net_pnl"] is None


def test_unfilled_slots_and_incomplete_cohorts_cannot_promote():
    roster, data = panel()
    c = r._cohort(*DAYS, [SYMBOL], roster, data, 1)
    assert c["unfilled"] == 4 and len(c["slots"]) == 5
    assert c["net_return"] == 0.018206
    s = r._summary([c] * 8)
    assert not r._passes(s, s)
    roster[DAYS[2]][SYMBOL] = ("industry", "suspended")
    c = r._cohort(*DAYS, [SYMBOL], roster, data, 1)
    assert c["net_return"] is None
    assert r._summary([c])["mean_all_cohort_net_return"] is None


def test_calendar_and_cli_report_recompute(tmp_path):
    cfg, a, b = fixture(n=45, count=20, kind="sample")
    p, q, z, out = [tmp_path / x for x in ("m.json", "roster.csv", "quotes.csv", "out.json")]
    p.write_text(json.dumps(cfg))
    q.write_bytes(a)
    z.write_bytes(b)
    cmd = ["ranked-cohort-replay", "--manifest", str(p), "--roster", str(q), "--bars", str(z)]
    assert main([*cmd, "--out", str(out)]) == 0
    report = json.loads(out.read_bytes())
    assert report["schema"] == r.SCHEMA and report["model_tokens"] == 0
    assert report["calendar_excluded_decision"] == cfg["sessions"][-2]
    for t in report["targets"].values():
        assert not t["proxy_policy_gate_pass"]
        for v in t["variants"].values():
            for c in v["heuristic_cohorts"]:
                i = cfg["sessions"].index(c["decision_date"])
                assert c["entry_date"] == cfg["sessions"][i + 1]
                assert c["earliest_exit_date"] == cfg["sessions"][i + 2]
    assert main([*cmd, "--verify", str(out)]) == 0
    report["warning"] = "tampered"
    out.write_bytes(encoded(report))
    assert main([*cmd, "--verify", str(out)]) == 2
