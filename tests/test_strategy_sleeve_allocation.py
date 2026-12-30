import json
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from evoquant import strategy_sleeve_allocation as sa
from evoquant.portfolio_compose import _selected, write_compose_demo
from evoquant.report import digest, encoded


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    p = write_compose_demo(tmp_path_factory.mktemp("sleeve") / "demo")
    return p


@pytest.fixture
def plan(tmp_path, source):
    # Reuse the frozen artificial research example, but every test has a
    # separate input workspace; no test mutates the canonical fixture.
    import shutil

    folder = tmp_path / "copy"
    shutil.copytree(source.parent, folder)
    return folder / source.name


def test_actual_training_replay_rejects_redundant_sleeves_and_preserves_cost_reserve(plan):
    r = sa.allocate(plan)
    assert r["schema"] == sa.SCHEMA and not r["evaluation_data_read"]
    assert not r["evaluation_dates_verified"] and not r["automatic_deployment"]
    source_plan = json.loads(plan.read_bytes())
    for asset, old in zip(r["assets"], sorted(source_plan["assets"], key=lambda x: x["symbol"]), strict=True):
        mined = json.loads((plan.parent / old["mining_report"]).read_bytes())
        # Old distinct-atom top-3 is not effective diversification; all three
        # artificial sources only have one surviving empirical sleeve.
        assert len(_selected(mined, 3)) == 3
        assert asset["active_slots"] == 1 and len(asset["sleeves"]) == 2
        assert asset["slot_vote"] == "0.266666" and asset["cash_vote"] == "0.733334"
        assert sum(D(s["weight"]) for s in asset["sleeves"]) == 1
        assert asset["sleeves"][-1]["spec"] == sa.CASH_SPEC
        assert any(
            "overlapping_active_signals" in p["reasons"] or "high_positive_net_return_correlation" in p["reasons"]
            for t in asset["checks"]
            for p in t["comparisons"]
        )
    marker = sa.evaluate(plan, r)
    assert marker["schema"] == sa.EVALUATION_SCHEMA
    assert marker["allocation_sha256"] == r["allocation_sha256"]
    reserve = D(r["policy"]["global_cash_reserve"])
    for name in ("base", "double_cost"):
        replay = marker["portfolio"]["results"][name]
        buys = [f for f in replay["fills"] if f["side"] == "buy"]
        assert buys
        for f in buys:
            assert f["open_caps_satisfied_after_fill"]
            eq, gross = f["open_equity_after_minor"], f["open_gross_after_minor"]
            assert D(eq - gross) >= reserve * eq
    assert sa.verify_evaluation(plan, r, marker)


def test_allocator_never_opens_evaluation_files_and_verifies_without_them(plan):
    baseline = sa.allocate(plan)
    p = json.loads(plan.read_bytes())
    for e in p["assets"]:
        (plan.parent / e["evaluation_csv"]).unlink()
    assert sa.allocate(plan) == baseline and sa.verify(plan, baseline)
    with pytest.raises(ValueError):
        sa.evaluate(plan, baseline)


def test_diversity_edge_cases_and_exact_clone_rejection():
    signs = tuple(i % 2 == 0 for i in range(24))
    returns = tuple(D(i % 3 - 1) / 100 for i in range(24))
    a = sa._Path("a", {}, {}, {}, signs, returns)
    b = sa._Path("b", {}, {}, {}, signs, returns)
    same = sa._diversity(a, b, D(".8"), D(".85"))
    assert D(same["signal_jaccard"]) == 1 and D(same["stressed_return_pearson"]) == 1
    assert same["reasons"] == ["overlapping_active_signals", "high_positive_net_return_correlation"]
    c = sa._Path("c", {}, {}, {}, tuple(not x for x in signs), tuple(-x for x in returns))
    different = sa._diversity(a, c, D(".8"), D(".85"))
    assert D(different["signal_jaccard"]) == 0 and D(different["stressed_return_pearson"]) == -1
    assert different["reasons"] == []
    unknown = sa._Path("d", {}, {}, {}, signs, (D(0),) * len(signs))
    assert "insufficient_common_ready_evidence" in sa._diversity(a, unknown, D(".8"), D(".85"))["reasons"]


def test_policy_reserve_cannot_override_frozen_mining_config(plan):
    p = sa.default_policy(plan)
    p["global_cash_reserve"] = "0.2"
    with pytest.raises(ValueError, match="conflicts"):
        sa.allocate(plan, p)
    p = sa.default_policy(plan)
    p["max_active_slots"] = 4
    with pytest.raises(ValueError, match="invalid bounded"):
        sa.allocate(plan, p)
    p = sa.default_policy(plan)
    p["asset_cash_vote"] = "0.999999"
    with pytest.raises(ValueError, match="rounds to zero"):
        sa.allocate(plan, p)


def test_mining_self_report_or_allocation_tampering_refused(plan):
    r = sa.allocate(plan)
    attacked = deepcopy(r)
    attacked["assets"][0]["cash_vote"] = "0"
    assert not sa.verify(plan, attacked)
    with pytest.raises(ValueError, match="does not reproduce"):
        sa.evaluate(plan, attacked)
    p = json.loads(plan.read_bytes())
    entry = p["assets"][0]
    path = plan.parent / entry["mining_report"]
    mined = json.loads(path.read_bytes())
    mined["eligible_ranking"].reverse()
    path.write_bytes(encoded(mined))
    entry["mining_report_sha256"] = digest(path.read_bytes())
    plan.write_bytes(encoded(p))
    with pytest.raises(ValueError, match="fully reproduce"):
        sa.allocate(plan)


def test_later_evaluation_reused_training_window_refuses_even_different_dates(plan):
    p = json.loads(plan.read_bytes())
    e = p["assets"][0]
    training = (plan.parent / e["training_csv"]).read_text().splitlines()
    rows = [training[0]]
    for i, line in enumerate(training[1:]):
        fields = line.split(",")
        fields[0] = str(date(2025, 1, 1) + timedelta(days=i))
        fields[1] = str(D(fields[1]) * 2)
        fields[2] = str(D(fields[2]) * 2)
        rows.append(",".join(fields))
    raw = ("\n".join(rows) + "\n").encode()
    (plan.parent / e["evaluation_csv"]).write_bytes(raw)
    e["evaluation_sha256"] = digest(raw)
    plan.write_bytes(encoded(p))
    r = sa.allocate(plan)
    assert not r["evaluation_data_read"]
    with pytest.raises(ValueError, match="duplicate proportional|reuses prior"):
        sa.evaluate(plan, r)


def test_cli_policy_allocation_evaluation_and_exclusive_output(plan, tmp_path):
    policy, allocation, result = (tmp_path / name for name in ("policy.json", "allocation.json", "result.json"))
    args = ["--plan", str(plan)]
    assert sa.main(["policy", *args, "--out", str(policy)]) == 0
    assert sa.main(["allocate", *args, "--policy", str(policy), "--out", str(allocation)]) == 0
    assert sa.main(["verify", *args, "--allocation", str(allocation)]) == 0
    assert sa.main(["evaluate", *args, "--allocation", str(allocation), "--out", str(result)]) == 0
    assert sa.main(["verify-evaluation", *args, "--allocation", str(allocation), "--result", str(result)]) == 0
    before = Path(allocation).read_bytes()
    assert sa.main(["allocate", *args, "--policy", str(policy), "--out", str(allocation)]) == 2
    assert before == allocation.read_bytes()
