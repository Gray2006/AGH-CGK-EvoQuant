"""Real causal scanner, execution proxy, CLI and desktop teacher/student workflow."""
from copy import deepcopy
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

import pytest
from test_market_scan import dates, raw

from evoquant import market_scan as ms
from evoquant import winrate_distillation as wd
from evoquant.cli import main
from evoquant.report import encoded
from evoquant.studio2 import Studio2


def panel(n=110, count=40):
    days = dates(n)
    cfg = {"schema": ms.SCHEMA, "as_of": days[-1] + "T10:00:00Z", "sessions": days,
           "scope": "mainboard", "dataset_kind": "synthetic", "source": "synthetic cents",
           "roster_source": "synthetic roster"}
    roster, bars = [], []
    prices = [D("10.00") + D(i) / 10 for i in range(count)]
    cent = D(".01")
    for t, day in enumerate(days):
        for i in range(count):
            sector = f"sector-{i % 4}"
            symbol = str(600001+i)
            op = prices[i]
            phase = (t // 9 + i // 4) % 4
            rate = (D(".025"), D("-.020"), D(".012"), D("-.009"))[phase]
            rate += D(((t + i * 7) % 5) - 2) / 1000
            close = max(cent, (op * (1+rate)).quantize(cent, rounding=ROUND_HALF_UP))
            upper = max((op * D("1.10")).quantize(cent, rounding=ROUND_HALF_UP), op + cent)
            roster.append([day, symbol, sector, "normal", day + "T01:00:00Z"])
            bars.append([day, symbol, op, max(op, close), min(op, close), close, 100000+i*2000+t*100,
                         (close * (100000+i*2000+t*100)).quantize(cent), upper, day+"T07:30:00Z"])
            prices[i] = close
    return cfg, raw(ms.ROSTER, roster), raw(ms.BARS, bars)


def teacher(report):
    t = report["training"]
    return {"schema": wd.TEACHER_SCHEMA, "target": wd.TARGET,
            "source": "independent synthetic external teacher fixture", "authorization": "owner-authorized-output",
            "training_keys_sha256": t["teacher_training_keys_sha256"],
            "rows": [{"decision_date": d, "symbol": s, "training_label_through": h,
                      "score_as_of": d+"T10:00:00Z", "score": .75 if int(s) % 2 else .25}
                     for d, s, h, _ in t["teacher_training_keys"]]}


@pytest.fixture(scope="module")
def evaluated():
    cfg, a, b = panel()
    report = wd.evaluate(cfg, a, b)
    return cfg, a, b, report


def test_actual_oof_models_and_full_rank_comparators(evaluated):
    cfg, _, _, report = evaluated
    t = report["training"]
    assert t["status"] == "trained_frozen" and t["oof_samples"] >= 100
    assert len(t["folds"]) == 2 and t["model_weights"]["student"] != t["model_weights"]["hard_only"]
    train, cal, test = report["feature_date_blocks"]
    for fold in t["folds"]:
        assert max(fold["train_dates"]) < fold["train_label_through"] < min(fold["score_dates"])
        assert set(fold["score_dates"]) <= set(train) and not set(fold["score_dates"]) & set(cal + test)
    assert set(report["summaries"]) == {"calibration", "holdout"}
    for row in report["records"]["holdout"]:
        assert set(row["ranks"]) == set(wd.ARMS)
        assert all(len(v["selected"]) == 5 for v in row["ranks"].values())
    for name in ("calibration", "holdout"):
        for cost in ("1", "2"):
            arms = report["summaries"][name]["costs"][cost]["arms"]
            assert all(x["planned_slots"] == report["summaries"][name]["days"] * 5 for x in arms.values())
    assert cfg["dataset_kind"] == "synthetic" and not report["declared_history_gate"]
    assert not report["automatic_promotion"] and not report["live_eligible"]
    summary = report["summaries"]["holdout"]["costs"]["2"]
    assert summary["paired_diagnostics"]["hard_only"]["block_lower"] == 0
    assert not summary["block_diagnostic_gate"]


def test_future_holdout_labels_cannot_change_training_or_earlier_rankings(evaluated):
    cfg, a, b, report = evaluated
    import csv
    import io

    rows = list(csv.reader(io.StringIO(b.decode())))[1:]
    # Remove final date prices, which is an unknown exit outcome and not a training input.
    filtered = raw(ms.BARS, [r for r in rows if r[0] != cfg["sessions"][-1]])
    other = wd.evaluate(cfg, a, filtered)
    assert other["training"] == report["training"]
    assert [r["ranks"] for r in other["records"]["holdout"]] == [r["ranks"] for r in report["records"]["holdout"]]
    assert other["summaries"]["holdout"]["costs"]["2"]["arms"]["student"]["unresolved_slots"] > 0
    assert not other["summaries"]["holdout"]["gate"]


def test_authorized_external_training_scores_and_strict_validation(evaluated):
    cfg, a, b, report = evaluated
    external = teacher(report)
    ex = wd.evaluate(cfg, a, b, encoded(external))
    assert ex["training"]["external_teacher"]["rows"] == report["training"]["oof_samples"]
    assert ex["training"]["model_weights"]["student"] != report["training"]["model_weights"]["student"]
    assert ex["training"]["model_weights"]["teacher_linear"] == report["training"]["model_weights"]["teacher_linear"]
    assert ex["training"]["external_teacher"]["provenance"] == "declared_not_independently_verified"
    required = report["training"]["teacher_training_keys"]
    for patch in (
        {"training_label_through": external["rows"][0]["decision_date"]},
        {"decision_date": report["feature_date_blocks"][2][0]},
        {"score": 1.1},
        {"score_as_of": "2024-12-01T10:00:00Z"},
    ):
        modified = deepcopy(external)
        modified["rows"][0].update(patch)
        with pytest.raises(ValueError):
            wd._external(encoded(modified), required)
    modified = deepcopy(external)
    modified["rows"][1] = modified["rows"][0]
    with pytest.raises(ValueError):
        wd._external(encoded(modified), required)
    with pytest.raises(ValueError):
        wd._external(encoded(external | {"authorization": "unknown"}), required)


def test_cli_and_desktop_exact_replay(evaluated, tmp_path):
    cfg, a, b, report = evaluated
    m, r, p, o, t = [tmp_path / f for f in ("manifest.json", "roster.csv", "prices.csv", "report.json", "teacher.json")]
    m.write_bytes(encoded(cfg))
    r.write_bytes(a)
    p.write_bytes(b)
    t.write_bytes(encoded(teacher(report)))
    cmd = ["winrate-distillation", "--manifest", str(m), "--roster", str(r), "--bars", str(p), "--teacher", str(t)]
    assert main([*cmd, "--out", str(o)]) == 0
    assert main([*cmd, "--verify", str(o)]) == 0
    bridge = Studio2(tmp_path / "workspace")
    args = {k: bridge._tools._register_selection("winrate-distillation", k, v)["token"] for k, v in
            {"scan_manifest": m, "scan_roster": r, "scan_bars": p, "teacher_export": t, "scan_report": o}.items()}
    output = bridge.run_action("winrate-distillation", args)
    assert output["ok"], output
    assert output["result"]["data"]["verified"]
    assert len(output["result"]["rows"]) == 20
    assert any(row["模型"] == "蒸馏学生" for row in output["result"]["rows"])
    generated = tmp_path / "workspace/studio2-managed" / output["result"]["data"]["path"]
    assert generated.read_bytes() == o.read_bytes()


def test_planned_win_denominator_never_hides_no_fill_or_unknown():
    from test_ranked_cohort_replay import DAYS, SYMBOL
    from test_ranked_cohort_replay import panel as proxy_panel

    from evoquant import ranked_cohort_replay as cr

    roster, data = proxy_panel()
    cohort = cr._cohort(*DAYS, [SYMBOL], roster, data, 1)
    result = wd._metrics([cohort])
    assert result["planned_slots"] == 5 and result["cash_slots"] >= 4
    assert result["planned_win_lower"] <= .2
    roster[DAYS[2]][SYMBOL] = ("industry", "suspended")
    unknown = wd._metrics([cr._cohort(*DAYS, [SYMBOL], roster, data, 1)])
    assert unknown["planned_win_lower"] == 0 and unknown["planned_win_upper"] == .2
    assert unknown["closed_net_positive_rate"] is None
    assert unknown["mean_all_cohort_net_return"] is None


def test_sample_does_not_fit_student():
    cfg, a, b = panel(n=45, count=20)
    cfg["dataset_kind"] = "sample"
    report = wd.evaluate(cfg, a, b)
    assert report["training"]["status"] == "insufficient_training_evidence"
    assert not report["declared_history_gate"] and not report["records"]["holdout"]
