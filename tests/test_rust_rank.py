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
    assert batch.calls == 14 and batch.fallbacks == 0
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
    from evoquant.rust_rank import TrainingShadow
    from evoquant.market_scan import TARGETS
    shadow = TrainingShadow()
    args = fixture(70, 24, kind="synthetic")
    expected = encoded(scan(*args))
    assert encoded(scan(*args, training_shadow=shadow, rank_batch=RankBatch(strict=True))) == expected
    assert (shadow.calls, shadow.errors, shadow.differences) == (len(TARGETS), 0, 0)
