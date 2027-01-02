import sys

import pytest
from test_market_scan import fixture

from evoquant.market_scan import scan
from evoquant.report import encoded
from evoquant.rust_rank import RankBatch


def test_scan_parity():
    native = pytest.importorskip("evo_rank")
    batch = RankBatch(strict=True)
    args = fixture(24, 160)
    assert encoded(scan(*args, rank_batch=batch)) == encoded(scan(*args))
    assert batch.sector_calls == batch.calls == 14 and batch.fallbacks == 0
    for columns in ([[float("nan")]], [[1.], []], [[0.]] * 257):
        with pytest.raises(ValueError):
            native.percentiles(columns)


def test_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "evo_rank", None)
    args = fixture()
    batch = RankBatch()
    assert encoded(scan(*args, rank_batch=batch)) == encoded(scan(*args))
    assert batch.fallbacks > 0 and batch.calls == 0


def test_training_parity():
    pytest.importorskip("evo_rank")
    from evoquant.market_scan import TARGETS
    from evoquant.rust_rank import TrainingShadow
    shadow = TrainingShadow()
    args = fixture(70, 24, kind="synthetic")
    expected = encoded(scan(*args))
    assert encoded(scan(*args, training_shadow=shadow, rank_batch=RankBatch(strict=True))) == expected
    assert (shadow.calls, shadow.errors, shadow.differences) == (len(TARGETS), 0, 0)


def test_native_fit_predict_and_fallback(monkeypatch):
    native = pytest.importorskip("evo_rank")
    from evoquant.rust_rank import NativeModel
    args = fixture(70, 24, kind="synthetic")
    baseline = encoded(scan(*args))
    model = NativeModel(strict=True)
    assert encoded(scan(*args, model=model, rank_batch=RankBatch(strict=True))) == baseline
    assert model.fits == 4 and model.batches >= 8 and not model.fallbacks
    monkeypatch.setattr(native, "predict", lambda *_: [float("nan")])
    fallback = NativeModel()
    assert encoded(scan(*args, model=fallback)) == baseline and fallback.fallbacks >= 8


def test_native_calibration_requires_dates_and_samples():
    import pytest
    native = pytest.importorskip("evo_rank")
    from evoquant.rust_rank import NativeModel
    model = NativeModel(strict=True)
    for n, days in ((19, 5), (20, 4), (20, 5)):
        data = [(i % days, None, i % 2) for i in range(n)]
        rates, counts, dates = model.calibrate(data, [1.] * n)
        assert counts[4] == n and dates[4] == days
        assert rates[4] == (.5 if days == 5 and n == 20 else None)
    assert model.calibrations == 3
    with pytest.raises(ValueError):
        native.calibrate([(0, float("nan"), 1)])


def test_sector_response_rejected_before_ranking(monkeypatch):
    native = pytest.importorskip("evo_rank")
    args = fixture(24, 24)
    monkeypatch.setattr(native, "sector_batch", lambda _, members, policy: [(float("nan"),) * 6] * len(members))
    batch = RankBatch()
    assert encoded(scan(*args, rank_batch=batch)) == encoded(scan(*args))
    assert batch.fallbacks == 14 and batch.sector_calls == 0
    with pytest.raises(ValueError, match="sector response"):
        scan(*args, rank_batch=RankBatch(strict=True))


def test_native_validation_rejects_bad_shapes_and_scalars():
    native = pytest.importorskip("evo_rank")
    assert not native.valid_columns([[True]], 1, 1, False)
    assert not native.valid_columns([[1.1]], 1, 1, True)
    assert not native.valid_columns([[0.]], 1, 2, True)
    assert not native.valid_sectors([(0., 0., 2., 0., 0., 1.)], 1)
    assert native.valid_sectors([None, (2., 0., 1., -1., 0., 0.)], 2)


def test_daily_hits_ties_small_days_and_invalid_counts(monkeypatch):
    native = pytest.importorskip("evo_rank")
    from evoquant.rust_rank import NativeModel

    days = [[(.1, "x", 1, .2)], [(.5, "B", 0, .3)] * 5 + [(.5, "A", 1, .2)]]
    model = NativeModel(strict=True)
    assert model.daily_hits(days) == [(1, 1, 1), (1, 0, 1)]
    assert model.evaluations == 1
    with pytest.raises(ValueError):
        native.daily_hits([[(float("nan"), "B", 1, 1.)]])
    monkeypatch.setattr(native, "daily_hits", lambda _: [(0, 0, 1), (0, 0, 1)])
    assert NativeModel().daily_hits(days) is None
    with pytest.raises(ValueError):
        model.daily_hits(days)


def test_decimal_risk_and_full_ledger(tmp_path, monkeypatch):
    import json
    from decimal import Decimal

    from evoquant.portfolio import covariance, portfolio_report, rust_portfolio, write_demo

    native = pytest.importorskip("evo_rank")
    path = write_demo(tmp_path / "demo")
    manifest = json.loads(path.read_bytes())
    for mode in ("inverse_volatility", "greedy_min_variance"):
        manifest["allocation_mode"] = mode
        path.write_bytes(encoded(manifest))
        expected = encoded(portfolio_report(path))
        with rust_portfolio(strict=True) as runtime:
            assert encoded(portfolio_report(path)) == expected
            assert runtime.matrices and runtime.settlements and not runtime.fallbacks
    prices = {"a": [Decimal(10), Decimal(9), Decimal(11)]}
    reference = covariance(prices, 2)
    monkeypatch.setattr(native, "decimal_gram", lambda *_: [float("nan")])
    with rust_portfolio() as runtime:
        assert covariance(prices, 2) == reference and runtime.fallbacks == 1


def test_large_matrix_auto_selection_and_rollback(monkeypatch):
    from decimal import Decimal
    from unittest.mock import Mock

    from evoquant.portfolio import covariance

    native = pytest.importorskip("evo_rank")
    measure = Mock(wraps=native.decimal_gram)
    monkeypatch.setattr(native, "decimal_gram", measure)
    prices = {str(i): [Decimal(100 + i + j % 37) for j in range(251)] for i in range(8)}
    monkeypatch.setenv("EVOQUANT_DISABLE_NATIVE", "1")
    expected = covariance(prices, 250)
    monkeypatch.delenv("EVOQUANT_DISABLE_NATIVE")
    covariance(prices, 249)
    assert not measure.called
    assert covariance(prices, 250) == expected
    measure.assert_called_once()
    measure.return_value = []
    assert covariance(prices, 250) == expected
