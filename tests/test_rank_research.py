from dataclasses import replace
from decimal import Decimal

import pytest

from evoquant.portfolio import load_portfolio, write_demo
from evoquant.rank_research import _features, _rank, factor_audit


def test_midrank_and_flat():
    assert _rank([1, 1, 1]) is None
    tied = _rank([1, 1, 5])
    assert tied[0] == tied[1] < tied[2]


def test_frozen_selection_and_no_current_close(tmp_path):
    _, assets, _, _ = load_portfolio(write_demo(tmp_path / "demo"))
    before = factor_audit(assets, 120, 121, 240)
    first = assets[0]
    bars = first.snapshot.bars
    future = tuple(replace(b, open=Decimal(100 + i), close=Decimal(101 + i)) for i, b in enumerate(bars[120:]))
    changed = replace(first, snapshot=replace(first.snapshot, bars=bars[:120] + future))
    assert _features(bars, 120) == _features(changed.snapshot.bars, 120)
    after = factor_audit((changed, *assets[1:]), 120, 121, 240)
    for field in ("training", "selected", "decisions"):
        assert before[field] == after[field]
    assert before["holdout"] != after["holdout"]
    with pytest.raises(ValueError):
        factor_audit(assets, 120, 120, 240)
    short = factor_audit(assets, 30, 31, 240)
    assert short["selected"] == [] and short["basket_holdout"]["mean_rank_ic"] is None


def test_identical_rank_factors_pruned(tmp_path):
    _, assets, _, _ = load_portfolio(write_demo(tmp_path / "demo"))
    series = []
    for slope, asset in enumerate(assets, 1):
        bars = tuple(
            replace(b, open=Decimal(100 + i * slope), close=Decimal(101 + i * slope))
            for i, b in enumerate(asset.snapshot.bars)
        )
        series.append(replace(asset, snapshot=replace(asset.snapshot, bars=bars)))
    result = factor_audit(series, 120, 121, 240)
    assert len(result["selected"]) == 1
    assert sum(reason.startswith("redundant") for reason in result["decisions"].values()) == 2
    assert result["basket_holdout"]["mean_rank_ic"] == 1
