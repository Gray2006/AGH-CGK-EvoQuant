import json
from copy import deepcopy

from test_market_scan import fixture, raw, rows

from evoquant import market_rank_audit as ra
from evoquant import market_scan as ms
from evoquant import sector_effect_audit as se
from evoquant.report import encoded


def test_frozen_two_arm_ablation_and_no_future_label_selection():
    cfg, roster, bars = fixture(n=70, count=60, kind="synthetic")
    first = se.audit(cfg, roster, bars)
    t = "limit_touch"
    model = first["models"][t]
    assert model["training_status"] == "frozen_training_only"
    assert all(model["weights"]["no_sector"][name] == 0 for name in se.SECTOR)
    assert len(model["holdout_days"]) >= 8
    assert model["paired_holdout"]["decision_dates"] == sum(row["decision_dates"] for row in model["regimes"].values())
    original = model["holdout_days"][0]
    symbol = original["arms"]["full"]["top5"][0]["symbol"]
    altered = raw(ms.BARS, [v for v in rows(bars) if v[:2] != [original["label_date"], symbol]])
    edited = se.audit(cfg, roster, altered)["models"][t]
    assert edited["weights"] == model["weights"]
    new = edited["holdout_days"][0]
    assert all(new["arms"][arm]["ranking_sha256"] == original["arms"][arm]["ranking_sha256"] for arm in se.ARMS)
    assert new["arms"]["full"]["top5"][0]["symbol"] == symbol
    assert new["arms"]["full"]["top5"][0]["label"] is None
    assert new["paired_lower"] <= new["paired_upper"]
    assert not first["automatic_promotion"] and first["model_calls"] == 0


def test_freezes_all_arms_before_any_label_lookup(monkeypatch):
    feats = [
        ms.Feature(str(600001 + i), "sector", (0.0,) * len(ms.FEATURES), tuple([i / 9] * len(ms.FEATURES)))
        for i in range(10)
    ]
    weights = {target: {arm: [0.0] + [1.0] * len(ms.FEATURES) for arm in se.ARMS} for target in ms.TARGETS}
    dates = ["2026-01-02", "2026-01-05"]
    roster = {day: {f.symbol: ("sector", "normal") for f in feats} for day in dates}
    data = {day: {f.symbol: ms.Bar(10.0, 11.0, 9.0, 10.0, 100.0, 1000.0, 11.0) for f in feats} for day in dates}
    calls = []
    freeze, label = ra._freeze_ranking, ra._label_for

    def before(*args, **kwargs):
        calls.append("rank")
        return freeze(*args, **kwargs)

    def after(*args, **kwargs):
        assert calls[:8] == ["rank"] * 8
        calls.append("label")
        return label(*args, **kwargs)

    monkeypatch.setattr(ra, "_freeze_ranking", before)
    monkeypatch.setattr(ra, "_label_for", after)
    result = se._decision_day(feats, *dates, roster, data, weights, "mixed", 0.5)
    assert set(result) == set(ms.TARGETS)
    assert all(x["feature_ready"] == 10 for x in result.values())


def test_no_sample_or_unknown_regime_claim():
    cfg, r, b = fixture(n=22, count=20, kind="sample")
    report = se.audit(cfg, r, b)
    assert all(m["training_status"] == "sample_only" and not m["holdout_days"] for m in report["models"].values())
    assert all(m["paired_holdout"]["paired_lower"] is None for m in report["models"].values())
    assert se._regime({}) == ("unknown", None)
    assert se._regime({"one": {"return_members": 10, "up_breadth": 0.4}})[0] == "weak"
    assert se._regime({"one": {"return_members": 10, "up_breadth": 0.6}})[0] == "strong"


def test_missing_outcomes_prevent_descriptive_advantage_claim():
    day = {
        "feature_ready": 20,
        "whole_pool_known": 19,
        "top5_overlap": 2,
        "arms": {
            "full": {"bounds": {"known": 5, "unfilled": 0, "lower": 0.8, "upper": 0.8}},
            "no_sector": {"bounds": {"known": 4, "unfilled": 0, "lower": 0.0, "upper": 0.2}},
        },
        "paired_lower": 0.6,
        "paired_upper": 0.8,
    }
    assert se._summarize([deepcopy(day) for _ in range(10)])["status"] == "insufficient_evidence"


def test_cli_recompute_and_tamper(tmp_path, capsys):
    import pytest

    cfg, r, b = fixture(n=22, count=20)
    m, rr, bb, out = [tmp_path / p for p in ("manifest.json", "roster.csv", "bars.csv", "report.json")]
    m.write_bytes(encoded(cfg))
    rr.write_bytes(r)
    bb.write_bytes(b)
    args = ["--manifest", str(m), "--roster", str(rr), "--bars", str(bb)]
    assert se.main(args + ["--out", str(out)]) == 0
    assert json.loads(out.read_bytes())["schema"] == se.SCHEMA
    assert se.main(args + ["--verify", str(out)]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    out.write_bytes(b"{}")
    with pytest.raises(SystemExit):
        se.main(args + ["--verify", str(out)])
