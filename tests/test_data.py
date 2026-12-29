from datetime import date

import pytest

from evoquant.data import parse, synthetic

HEADER = b"date,open,close,volume,tradable\n"
VALID = HEADER + b"2020-01-02,10,11,100,1\n2020-01-03,11,11,0,0\n"


def test_exact_snapshot():
    import hashlib

    snap = parse(VALID)
    assert snap.sha256 == hashlib.sha256(VALID).hexdigest()
    assert snap.bars[1].day == date(2020, 1, 3)
    assert not snap.bars[1].tradable
    assert snap.raw == VALID


@pytest.mark.parametrize(
    "raw",
    [
        b"date,close,open,volume,tradable\n2020-01-02,10,11,100,1\n2020-01-03,11,11,0,0\n",
        VALID.replace(b"2020-01-03", b"2020-01-02"),
        VALID.replace(b"2020-01-03", b"2020-01-01"),
        VALID.replace(b"2020-01-03", b"20200103"),
        VALID.replace(b"10,11", b"NaN,11"),
        VALID.replace(b"10,11", b"Infinity,11"),
        VALID.replace(b"10,11", b"0,11"),
        VALID.replace(b"10,11", b"0.0001,11"),
        VALID.replace(b"10,11", b"1_0,11"),
        VALID.replace(b"10,11", b"1e1,11"),
        VALID.replace(b"10,11", b"-1,11"),
        VALID.replace(b"10,11", b"1000000000001,11"),
        VALID.replace(b"10,11", b"1.000000001,11"),
        VALID.replace(b"100,1", b"0,1"),
        VALID.replace(b"100,1", b"100,0"),
        VALID.replace(b"100,1", b"100,True"),
        VALID.replace(b"100,1", b"10.5,1"),
        VALID.replace(b"100,1", b"100,1,1"),
        VALID.replace(b"11,11,0,0", b"11,12,0,0"),
        VALID.replace(b"11,11,0,0", b"12,12,0,0"),
        VALID.replace(b"10,11", b",11"),
        HEADER + b"2020-01-02,10,11,100,1\n",
        b"\xff\xfe",
    ],
)
def test_bad_data_fails_closed(raw):
    with pytest.raises(ValueError):
        parse(raw)


def test_synthetic_is_deterministic():
    a, b = synthetic(), synthetic()
    assert len(a.bars) == 240
    assert a.raw == b.raw
    assert all(x.day < y.day for x, y in zip(a.bars, a.bars[1:]))
