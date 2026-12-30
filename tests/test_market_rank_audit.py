import json
from copy import deepcopy

from test_market_scan import fixture, raw, rows

from evoquant import market_rank_audit as audit
from evoquant import market_scan as ms
from evoquant.cli import main
from evoquant.report import encoded


def test_frozen_full_rank_before_any_labels_and_no_replacement(monkeypatch):
    n = 400
    feats = [
        ms.Feature(str(600001 + i), "sector", (0.0,) * len(ms.FEATURES), (i / n,) + (0.0,) * (len(ms.FEATURES) - 1))
        for i in range(n)
    ]
    weights = [0.0, 10.0] + [0.0] * (len(ms.FEATURES) - 1)
    models = {k: (weights, 0.1, [0.1, 0.9], [None, None, None]) for k in ms.TARGETS}
    dates = ["2026-01-02", "2026-01-05"]
    roster = {day: {f.symbol: ("sector", "normal") for f in feats} for day in dates}
    data = {day: {f.symbol: ms.Bar(10.0, 11.0, 9.0, 10.0, 100.0, 1000.0, 11.0) for f in feats} for day in dates}
    expected = [f.symbol for f in reversed(feats[-5:])]
    # The first label lookup must occur only after all model and baseline lists were frozen.
    calls = []
    old_freeze, old_label = audit._freeze_ranking, audit._label_for

    def freeze(*args, **kwargs):
        calls.append("rank")
        return old_freeze(*args, **kwargs)

    def label(*args, **kwargs):
        assert calls[:8] == ["rank"] * 8
        calls.append("label")
        return old_label(*args, **kwargs)

    monkeypatch.setattr(audit, "_freeze_ranking", freeze)
    monkeypatch.setattr(audit, "_label_for", label)
    first = audit._decision_day(feats, *dates, roster, data, models)
    data2 = deepcopy(data)
    r2 = deepcopy(roster)
    data2[dates[1]].pop(expected[0])
    r2[dates[1]][expected[1]] = ("sector", "suspended")
    data2[dates[1]][expected[2]] = ms.Bar(10.0, 11.0, 9.0, 10.0, 100.0, 1000.0, None)
    calls.clear()
    second = audit._decision_day(feats, *dates, r2, data2, models)
    for t in ms.TARGETS:
        f, s = first[t], second[t]
        assert f["model_ranking_sha256"] == s["model_ranking_sha256"]
        assert f["heuristic_ranking_sha256"] == s["heuristic_ranking_sha256"]
        assert [x["symbol"] for x in s["model_top5"]] == expected
        assert s["model_top5"][0]["label_status"] == "next_quote_unavailable"
        assert s["model_top5"][1]["label_status"] == "next_suspended"
        assert s["model_bounds"]["planned"] == 5 and s["model_bounds"]["selected"] == 5
        assert s["model_bounds"]["unresolved"] == (3 if t in {"limit_touch", "limit_close"} else 2)
        assert s["probability_audit"]["supported"] == 0
        assert s["feature_ready"] == 400


def test_probability_gate_separate_from_rank_gate():
    days = []
    for _ in range(8):
        days.append(
            {
                "feature_ready": 1000,
                "whole_pool_known": 1000,
                "whole_pool_lower": 0.01,
                "whole_pool_upper": 0.01,
                "heuristic_bounds": {"known": 5, "hits": 1, "unfilled": 0, "lower": 0.2, "upper": 0.2},
                "model_bounds": {"known": 5, "hits": 2, "unfilled": 0, "lower": 0.4, "upper": 0.4},
                "probability_audit": {
                    "scored_known": 0,
                    "supported": 0,
                    "squared_error": 0.0,
                    "baseline_error": 0.0,
                    "buckets": [],
                },
            }
        )
    result = audit._aggregate(days, True)
    assert result["model_rank_pass"] and not result["probability_pass"]
    # Unknown selected outcomes must worsen the conservative rank lower bound, even though
    # the pool resolution and supported probability might be high.
    for d in days:
        d["model_bounds"] = {"known": 4, "hits": 2, "unfilled": 0, "lower": 0.4, "upper": 0.6}
        d["probability_audit"] = {
            "scored_known": 1000,
            "supported": 1000,
            "squared_error": 5.0,
            "baseline_error": 10.0,
            "buckets": [[0, 1000, 10.0, 10]],
        }
    failed = audit._aggregate(days, True)
    assert not failed["model_rank_pass"] and failed["probability_pass"]


def test_full_panel_and_no_future_coverage_filter():
    cfg, r, b = fixture(n=70, count=300, kind="synthetic")
    first = audit.audit(cfg, r, b)
    t = "limit_touch"
    record = first["models"][t]["holdout_days"][0]
    day, following = record["decision_date"], record["label_date"]
    assert record["feature_ready"] == 300
    assert (
        first["models"][t]["train_calibration"][0]["label_blind_sampled"]
        < first["models"][t]["train_calibration"][0]["full_feature_ready_count"]
    )
    assert len(record["model_top5"]) == 5
    top = record["model_top5"][0]["symbol"]
    excluded = {top} | {str(600001 + i) for i in range(30)}
    altered = raw(ms.BARS, [v for v in rows(b) if not (v[0] == following and v[1] in excluded)])
    second = audit.audit(cfg, r, altered)
    new = second["models"][t]["holdout_days"][0]
    assert new["decision_date"] == day and new["feature_ready"] == 300
    assert record["model_ranking_sha256"] == new["model_ranking_sha256"]
    assert record["heuristic_ranking_sha256"] == new["heuristic_ranking_sha256"]
    assert new["model_top5"][0]["symbol"] == top and new["model_top5"][0]["label"] is None
    assert second["coverage"][following]["coverage"] < 0.95
    assert day not in second["skipped_decision_dates_today_only"]
    assert all(
        v["historical_calibrated_estimate"] is None
        for group in second["rankings"].values()
        for v in group["candidates"]
    )


def test_legacy_observer_is_optional_and_cli_replay(tmp_path, capsys):
    cfg, r, b = fixture(n=22, count=20)
    ss, ro, da, late = ms._load(cfg, r, b)
    legacy = ms._market_features(cfg, ss, ro, da, late)
    observed = []
    new = ms._market_features(
        cfg, ss, ro, da, late, observer=lambda day, fs: observed.append((day, len(fs))), observe_dates={ss[-2]}
    )
    assert legacy == new and observed == [(ss[-2], 20)]
    manifest, roster, bars, out = [tmp_path / p for p in ("manifest.json", "roster.csv", "bars.csv", "report.json")]
    manifest.write_bytes(encoded(cfg))
    roster.write_bytes(r)
    bars.write_bytes(b)
    args = ["market-rank-audit", "--manifest", str(manifest), "--roster", str(roster), "--bars", str(bars)]
    assert main(args + ["--out", str(out)]) == 0
    report = json.loads(out.read_bytes())
    assert report["schema"] == audit.REPORT
    assert main(args + ["--verify", str(out)]) == 0 and "VERIFIED" in capsys.readouterr().out
    out.write_bytes(b"{}")
    assert main(args + ["--verify", str(out)]) != 0
