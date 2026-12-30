from decimal import Decimal as D

import pytest

from evoquant.panel_research import panel_samples, panel_study
from evoquant.rank_research import _rank


def test_dynamic_coverage_preserves_unpriced_and_requires_prior_closes():
    panel = {i: {s: (D(10 + i * s), D(11 + i * s)) for s in range(5)} for i in range(60)}
    del panel[26][0]
    del panel[20][1]
    rows, counts = panel_samples(panel, sorted(panel), 0, 60)
    assert counts[0] == {"entry": "21", "signals": 4, "labels": 3, "unpriced": 1}
    assert counts[1]["signals"] == 4
    assert counts[2]["signals"] == 3
    assert counts[-1]["signals"] == 5
    assert len(rows) == len(counts)


def test_no_label_leakage_across_gap():
    panel = {i: {s: (D(10 + i * s), D(11 + i * s)) for s in range(5)} for i in range(220)}
    before = panel_study(panel, 100, 100)[0]
    for i in range(100, 220):
        panel[i] = {s: (D(2000 - i * s), D(11 + i * s)) for s in range(5)}
    after = panel_study(panel, 100, 100)[0]
    assert before["training"] == after["training"]
    assert before["selected"] == after["selected"]
    assert before["holdout"] != after["holdout"]
    with pytest.raises(ValueError):
        panel_study(panel, 100, 100, 0)


def test_large_tied_universe():
    ranks = _rank([0] * 3000 + [1] * 3000)
    assert len(ranks) == 6000
    assert ranks[0] == ranks[2999] == -ranks[-1]


def test_missing_exit_marks_window_incomplete():
    panel = {i: {s: (D(10 + i * s), D(11 + i * s)) for s in range(5)} for i in range(220)}
    assert panel_study(panel, 100, 100)[0]["label_coverage_passed"]
    panel[127].clear()
    result = panel_study(panel, 100, 100)[0]
    assert not result["label_coverage_passed"]
    assert result["coverage"][0]["unpriced"] == 5
