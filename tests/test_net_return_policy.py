import json
from copy import deepcopy

from test_market_scan import dates, fixture
from test_ranked_cohort_replay import DAYS, SYMBOL, panel

from evoquant import market_scan as ms
from evoquant import net_return_policy as p
from evoquant import ranked_cohort_replay as cr
from evoquant.cli import main
from evoquant.report import encoded


def feature(i, rank):
    return ms.Feature(str(600001 + i), "industry", (0.0,) * len(ms.FEATURES), (rank,) + (0.5,) * (len(ms.FEATURES) - 1))


def test_two_session_purge_prevents_label_bleed():
    sessions = dates(120)
    train, cal, test = p._blocks(sessions)
    assert sessions.index(train[-1]) + 2 < sessions.index(cal[0])
    assert sessions.index(cal[-1]) + 2 < sessions.index(test[0])
    assert sessions.index(test[-1]) + 2 == len(sessions) - 1


def test_ridge_is_deterministic_signed_not_probability():
    samples = [(feature(i, i / 100), (i / 100 - 0.5) * 0.05) for i in range(100)]
    w = p._fit(samples)
    assert w == p._fit(samples) and w[1] > 0
    assert p._predict(w, feature(0, 0)) < 0 < p._predict(w, feature(100, 1))


def test_all_ranks_frozen_before_outcome_and_cash_abstains(monkeypatch):
    weights = [0.0, 0.1] + [0.0] * (len(ms.FEATURES) - 1)
    features = [feature(i, i / 10) for i in range(10)]
    roster, data = panel()
    calls = []
    real = p._freeze

    def freeze(*args):
        x = real(*args)
        calls.append("frozen")
        return x

    old = cr._slot

    def slot(*args):
        assert calls == ["frozen"]
        return old(*args)

    monkeypatch.setattr(p, "_freeze", freeze)
    monkeypatch.setattr(cr, "_slot", slot)
    first = p._evaluate_day(features, *DAYS, roster, data, weights)
    assert len(first["model_top5"]) == 4
    assert first["variants"]["1"]["model"]["intentional_cash"] == 1
    assert first["variants"]["1"]["model"]["unfilled"] == 0
    roster2 = deepcopy(roster)
    roster2[DAYS[1]].clear()
    calls.clear()
    second = p._evaluate_day(features, *DAYS, roster2, data, weights)
    assert first["model_rank_sha256"] == second["model_rank_sha256"]
    assert first["model_top5"] == second["model_top5"]
    assert first["benchmark_ranks"] == second["benchmark_ranks"]
    zero = p._policy_cohort(*DAYS, [], roster, data, 1)
    assert zero["intentional_cash"] == 5 and zero["net_return"] == 0
    assert not cr._passes(cr._summary([zero] * 8), cr._summary([zero] * 8))


def test_cash_policy_does_not_conflate_missing_fill():
    roster, data = panel()
    roster[DAYS[2]][SYMBOL] = ("industry", "suspended")
    cohort = p._policy_cohort(*DAYS, [SYMBOL], roster, data, 1)
    assert cohort["slots"][0]["unresolved_shares"] == 1900
    assert cohort["intentional_cash"] == 4
    assert not cohort["complete"] and cohort["net_return"] is None


def test_cli_exact_verification_and_sample_no_promotion(tmp_path):
    cfg, a, b = fixture(n=45, count=20, kind="sample")
    m, r, s, o = [tmp_path / x for x in ("m.json", "r.csv", "b.csv", "o.json")]
    m.write_text(json.dumps(cfg))
    r.write_bytes(a)
    s.write_bytes(b)
    cmd = ["net-return-policy", "--manifest", str(m), "--roster", str(r), "--bars", str(s)]
    assert main([*cmd, "--out", str(o)]) == 0
    report = json.loads(o.read_bytes())
    assert report["schema"] == p.SCHEMA and report["weights"] is None
    assert report["model_tokens"] == 0 and not report["policy_gate_pass"]
    assert main([*cmd, "--verify", str(o)]) == 0
    report["policy_gate_pass"] = True
    o.write_bytes(encoded(report))
    assert main([*cmd, "--verify", str(o)]) == 2
