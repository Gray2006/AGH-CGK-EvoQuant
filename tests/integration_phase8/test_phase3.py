from __future__ import annotations

import random
import struct
from datetime import UTC, datetime, timedelta

import pytest
from phase3_fixtures import entropy_fixture, load_fixture, load_legacy

from evoquant import market_scan as s
from evoquant.experimental_market_input import MAX_NUMBERS, MAX_STAMPS, MAX_SYMBOLS, CachedMarketChecks
from evoquant.experimental_rank_native import InstalledRankBackend
from evoquant.report import encoded

legacy = load_legacy()
fix = load_fixture()


def equal_result(fn, a, b):
    try:
        want = fn(a)
    except Exception as exc:  # noqa: BLE001 - compare arbitrary domain failures
        with pytest.raises(type(exc)) as got:
            fn(b)
        assert str(exc) == str(got.value)
    else:
        actual = fn(b)
        assert actual == want


def make_checks():
    days = ["2024-01-02"]
    return CachedMarketChecks(
        days,
        legacy._stamp("2024-01-02T10:00:00Z"),
        stamp=legacy._stamp,
        symbol=legacy._symbol,
        number=legacy._num,
        cutoff=legacy._cutoff,
    )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0",
        "0.00000001",
        "1",
        "01.000",
        "1000000000000000",
        "1000000000000001",
        "1.123456789",
        "NaN",
        "-1",
        "1e3",
        "١٢.٣٤",
        "²",
        "1.0 ",
        "\x00",
        "１.２",
    ],
)
def test_original_numeric_rules_exact(value):
    c = make_checks()
    for optional in (False, True):
        expected = lambda optional=optional: legacy._num(value, optional=optional, positive=True)
        actual = lambda optional=optional: c.optional_positive(value) if optional else c.positive(value)
        try:
            want = expected()
        except Exception as exc:  # noqa: BLE001 - compare arbitrary domain failures
            with pytest.raises(type(exc)) as got:
                actual()
            assert str(exc) == str(got.value)
        else:
            assert actual() == want
            assert actual() == want


@pytest.mark.parametrize(
    "value",
    [
        "2024-01-02T07:00:00Z",
        "2024-01-02T10:00:00Z",
        "2024-01-02T10:00:01Z",
        "2024-02-30T10:00:00Z",
        "2024-01-02T07:00:00+00:00",
        "2024-01-02 07:00:00Z",
        "２０２４-01-02T07:00:00Z",
        "2024-01-02T24:00:00Z",
    ],
)
def test_canonical_timestamp_exact(value):
    c = make_checks()
    try:
        want = legacy._stamp(value)
    except ValueError as exc:
        for _ in range(2):
            with pytest.raises(ValueError) as err:
                c.stamp(value)
            assert str(exc) == str(err.value)
        assert c.cache_info()["timestamp"]["currsize"] == 0
    else:
        assert c.stamp(value) == want and c.stamp(value) == want
        assert c.cache_info()["timestamp"]["hits"] == 1


def test_caches_bounded_and_scan_local():
    c = make_checks()
    base = datetime(2024, 1, 2, tzinfo=UTC)
    for i in range(MAX_STAMPS + 100):
        c.stamp((base + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for i in range(MAX_SYMBOLS + 100):
        c.symbol(f"{600000 + i:06d}")
    for i in range(MAX_NUMBERS + 100):
        c.positive(str(i + 1))
    info = c.cache_info()
    assert info["timestamp"]["currsize"] == MAX_STAMPS
    assert info["symbol"]["currsize"] == MAX_SYMBOLS
    assert info["positive"]["currsize"] == MAX_NUMBERS
    for other in make_checks().cache_info().values():
        assert other["currsize"] == 0
    print("bounded cache", info)


def report_cases():
    cases = [fix.fixture(), fix.fixture(n=70, count=24, kind="synthetic"), entropy_fixture(fix, n=22, count=80)]
    cfg, r, b = fix.fixture(count=40)
    rows = fix.rows(b)
    for row in rows:
        if row[:2] == [cfg["sessions"][-1], "600001"]:
            row[-1] = cfg["sessions"][-1] + "T11:00:00Z"
            row[2:9] = ["UNAVAILABLE"] * 7
    cases.append((cfg, r, fix.raw(s.BARS, rows)))
    cfg, r, b = fix.fixture(count=40)
    rows = [row for row in fix.rows(b) if row[:2] != [cfg["sessions"][-3], "600001"]]
    cases.append((cfg, r, fix.raw(s.BARS, rows)))
    return cases


def test_reports_default_cache_native_and_combined_are_exact():
    pytest.importorskip("_evo_rank_native")
    native = InstalledRankBackend(s._percentiles, min_rows=0)
    for args in report_cases():
        want = encoded(legacy.scan(*args))
        assert encoded(s.scan(*args)) == want
        assert encoded(s.scan(*args, experimental_input_cache=True)) == want
        assert encoded(s.scan(*args, rank_batch=native.rank)) == want
        assert encoded(s.scan(*args, experimental_input_cache=True, rank_batch=native.rank)) == want
    assert native.native_columns > 2000
    print("five reports exact in four candidate modes, actual native columns", native.native_columns)


@pytest.mark.parametrize(
    "mutate",
    [
        "duplicate",
        "outside",
        "invalid-symbol",
        "known-late",
        "known-invalid",
        "future",
        "close-early",
        "arrival-invalid",
        "upper-bound",
        "ohlc",
        "bad-amount",
        "bad-volume",
        "negative-price",
        "signed-price",
        "timestamp-plus-offset",
    ],
)
def test_bad_inputs_refused_same_exception_and_message(mutate):
    cfg, r, b = fix.fixture()
    rs, bs = fix.rows(r), fix.rows(b)
    if mutate == "duplicate":
        bs.append(bs[0])
    elif mutate == "outside":
        bs[0][1] = "699999"
    elif mutate == "invalid-symbol":
        rs[0][1] = "xxxxx"
    elif mutate == "known-late":
        rs[0][-1] = rs[0][0] + "T10:00:01Z"
    elif mutate == "known-invalid":
        rs[0][-1] = rs[0][0] + "T24:00:00Z"
    elif mutate == "future":
        cfg["as_of"] = cfg["sessions"][-1] + "T06:59:59Z"
    elif mutate == "close-early":
        bs[0][-1] = bs[0][0] + "T06:59:59Z"
    elif mutate == "arrival-invalid":
        bs[0][-1] = bs[0][0] + "T24:00:00Z"
    elif mutate == "upper-bound":
        bs[0][-2] = "0.01"
    elif mutate == "ohlc":
        bs[0][4] = "999"
    elif mutate == "bad-amount":
        bs[0][7] = "NaN"
    elif mutate == "bad-volume":
        bs[0][6] = "0"
    elif mutate == "negative-price":
        bs[0][3] = "-9"
    elif mutate == "signed-price":
        bs[0][5] = "+10"
    elif mutate == "timestamp-plus-offset":
        bs[0][-1] = bs[0][0] + "T07:00:00+00:00"
    args = (cfg, fix.raw(s.ROSTER, rs), fix.raw(s.BARS, bs))
    with pytest.raises(ValueError) as expected:
        legacy.scan(*args)
    for flag in (False, True):
        with pytest.raises(type(expected.value)) as actual:
            s.scan(*args, experimental_input_cache=flag)
        assert str(expected.value) == str(actual.value)


def test_cutoff_inclusive_and_unavailable_payload_not_parsed():
    cfg, r, b = fix.fixture(count=40)
    rs, bs = fix.rows(r), fix.rows(b)
    day = cfg["sessions"][-1]
    for row in rs:
        if row[:2] == [day, "600001"]:
            row[-1] = day + "T10:00:00Z"
    for row in bs:
        if row[:2] == [day, "600001"]:
            row[-1] = day + "T07:00:00Z"
        elif row[:2] == [day, "600002"]:
            row[-1] = day + "T10:00:00Z"
        elif row[:2] == [day, "600003"]:
            row[-1] = day + "T10:00:01Z"
            row[2:9] = ["NOT AVAILABLE"] * 7
    args = (cfg, fix.raw(s.ROSTER, rs), fix.raw(s.BARS, bs))
    want = encoded(legacy.scan(*args))
    got = s.scan(*args, experimental_input_cache=True)
    assert encoded(got) == want and got["coverage"][day]["late_rows"] == 1
    assert "600001" in got["features"] and "600002" in got["features"] and "600003" not in got["features"]


def bits(columns):
    return b"".join(struct.pack(f"<{len(c)}d", *c) for c in columns)


def test_packaged_native_differential():
    pytest.importorskip("_evo_rank_native")
    b = InstalledRankBackend(s._percentiles, min_rows=0)
    rng = random.Random(20270101)
    cases = [[[]], [[1]], [[-0.0, 0.0, -1.0, 1.0]], [[2**53, -(2**53), 0]], [[42.0] * 6500]]
    for _ in range(100):
        n = rng.randrange(0, 1200)
        cases.append(
            [
                [rng.choice([rng.random(), rng.randrange(-50, 50), 0.0, -0.0]) for _ in range(n)]
                for _ in range(rng.randint(1, 13))
            ]
        )
    cases.append([[rng.random() for _ in range(6500)] for _ in range(13)])
    for batch in cases:
        assert bits(b.rank(batch)) == bits([legacy._percentiles(c) for c in batch])
    print(
        "packaged native",
        len(cases),
        sum(map(len, cases)),
        sum(len(c) for batch in cases for c in batch),
        b.module.__file__,
    )
