from __future__ import annotations

import pytest
from phase4_fixtures import generated, load_legacy, raw, rows

from evoquant import market_scan as s
from evoquant.experimental_market_adaptive import (
    BYPASS_CALLS,
    CACHED_CALLS,
    ENTER_HIT_PERCENT,
    EXIT_HIT_PERCENT,
    PROBE_CALLS,
    AdaptiveMarketChecks,
    AdaptiveParser,
)
from evoquant.experimental_market_input import MAX_NUMBERS, MAX_STAMPS, MAX_SYMBOLS
from evoquant.experimental_rank_native import InstalledRankBackend
from evoquant.report import encoded

legacy = load_legacy()


def sum_audit(a):
    return a["cache_hits"] + a["cache_misses"] + a["bypass_calls"] + a["fault_bypass_calls"] + a["unclassified_calls"]


def check_audit(a, expected=None):
    assert sum_audit(a) == a["successful_calls"]
    assert 0 <= a["cache_currsize"] <= a["cache_maxsize"]
    if expected is not None:
        assert a["successful_calls"] == expected


def test_repeated_admits_and_retains():
    counter = 0

    def parse(value):
        nonlocal counter
        counter += 1
        return value.upper()

    p = AdaptiveParser(parse, 32)
    for _ in range(PROBE_CALLS + 2 * CACHED_CALLS + 17):
        assert p("same") == "SAME"
    a = p.audit()
    check_audit(a, PROBE_CALLS + 2 * CACHED_CALLS + 17)
    assert a["mode"] == "cached" and a["admissions"] == 1 and a["bypass_calls"] == 0
    assert counter == a["cache_misses"] == 1 and a["policy_faults"] == 0


def test_entropy_bypasses_and_reprobes_without_skips():
    calls = []

    def parse(value):
        calls.append(value)
        return int(value)

    p = AdaptiveParser(parse, 48)
    n = PROBE_CALLS * 2 + BYPASS_CALLS + 50
    for i in range(n):
        assert p(str(i)) == i
    a = p.audit()
    check_audit(a, n)
    assert calls == [str(i) for i in range(n)]
    assert a["cache_hits"] == 0 and a["bypass_windows_entered"] == 2
    assert a["probe_windows"] == 2 and a["admissions"] == 0 and a["bypass_calls"] > BYPASS_CALLS


def test_repeat_then_entropy_then_repeated_adapts():
    p = AdaptiveParser(int, 128)
    for _ in range(PROBE_CALLS):
        assert p("7") == 7
    assert p.audit()["mode"] == "cached"
    for i in range(CACHED_CALLS):
        assert p(str(1000 + i)) == 1000 + i
    assert p.audit()["mode"] == "bypass"
    for _ in range(BYPASS_CALLS):
        assert p("8") == 8
    assert p.audit()["mode"] == "probe"
    for _ in range(PROBE_CALLS):
        assert p("8") == 8
    a = p.audit()
    check_audit(a)
    assert a["mode"] == "cached" and a["admissions"] == 2 and a["probe_windows"] == 2


def test_entropy_then_repeat_recovers():
    p = AdaptiveParser(int, 128)
    for i in range(PROBE_CALLS):
        p(str(i))
    assert p.audit()["mode"] == "bypass"
    for _ in range(BYPASS_CALLS + PROBE_CALLS):
        p("9")
    a = p.audit()
    check_audit(a)
    assert a["mode"] == "cached" and a["admissions"] == 1


def test_policy_threshold_bounds_exact():
    f = AdaptiveParser._next_mode
    assert f("probe", 60, 100) == "cached"
    assert f("probe", 59, 100) == "bypass"
    assert f("cached", 35, 100) == "cached"
    assert f("cached", 34, 100) == "bypass"
    assert (ENTER_HIT_PERCENT, EXIT_HIT_PERCENT) == (60, 35)


def test_prefix_decision_independent_of_future_suffix():
    prefix = [str(i % 7) for i in range(PROBE_CALLS + CACHED_CALLS + 13)]
    a, b = AdaptiveParser(int, 64), AdaptiveParser(int, 64)
    for item in prefix:
        assert a(item) == b(item)
    snapshot = a.audit().copy()
    assert snapshot == b.audit()
    for item in (str(i + 10000) for i in range(CACHED_CALLS + 17)):
        a(item)
    for item in ("5" for _ in range(CACHED_CALLS + 17)):
        b(item)
    assert snapshot["successful_calls"] == len(prefix)
    assert a.audit()["mode"] == "bypass" and b.audit()["mode"] == "cached"
    check_audit(a.audit())
    check_audit(b.audit())


def test_parser_domain_error_propagates_without_retry_or_policy_fault():
    calls = []

    def parse(v):
        calls.append(v)
        if v == "bad":
            raise ValueError("exact old domain failure")
        return int(v)

    p = AdaptiveParser(parse, 32)
    for _ in range(PROBE_CALLS - 1):
        p("1")
    with pytest.raises(ValueError, match="exact old domain failure"):
        p("bad")
    assert calls.count("bad") == 1
    a = p.audit()
    check_audit(a, PROBE_CALLS - 1)
    assert a["policy_faults"] == 0 and a["mode"] == "probe"
    assert p("1") == 1
    assert p.audit()["mode"] == "cached"


def test_policy_fault_returns_current_value_and_permanently_bypasses(monkeypatch):
    called = []

    def parse(v):
        called.append(v)
        return int(v)

    p = AdaptiveParser(parse, 32)

    def broken(*_):
        raise RuntimeError("injected policy-only failure")

    monkeypatch.setattr(AdaptiveParser, "_next_mode", staticmethod(broken))
    for i in range(PROBE_CALLS):
        assert p(str(i)) == i
    a = p.audit()
    check_audit(a, PROBE_CALLS)
    assert a["mode"] == "fault-bypass" and a["policy_faults"] == 1 and a["unclassified_calls"] == PROBE_CALLS
    for _ in range(17):
        assert p("1") == 1
    a = p.audit()
    check_audit(a, PROBE_CALLS + 17)
    assert a["fault_bypass_calls"] == 17
    assert called == [str(i) for i in range(PROBE_CALLS)] + ["1"] * 17


def test_keyboard_interrupt_not_swallowed(monkeypatch):
    p = AdaptiveParser(int, 32)

    def broken(*_):
        raise KeyboardInterrupt()

    monkeypatch.setattr(AdaptiveParser, "_next_mode", staticmethod(broken))
    for _ in range(PROBE_CALLS - 1):
        p("1")
    with pytest.raises(KeyboardInterrupt):
        p("1")


@pytest.mark.parametrize("mode", ["repeated", "entropy", "mixed", "reverse"])
def test_independent_complete_reports_and_normalized_input(mode):
    args = generated(mode, n=22, count=220)
    legacy_report = encoded(legacy.scan(*args))
    audit = {}
    assert encoded(s.scan(*args)) == legacy_report
    assert encoded(s.scan(*args, experimental_input_cache=True)) == legacy_report
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == legacy_report
    assert audit["policy"] == "adaptive/1"
    for key, cap in (("timestamp", MAX_STAMPS), ("positive", MAX_NUMBERS)):
        a = audit[key]
        check_audit(a)
        assert a["cache_maxsize"] == cap and a["policy_faults"] == 0
    assert audit["symbol"]["maxsize"] == MAX_SYMBOLS
    print(
        mode,
        audit["timestamp"]["mode"],
        audit["positive"]["mode"],
        audit["timestamp"]["admissions"],
        audit["positive"]["admissions"],
    )


def test_real_scan_fault_recovery_same_full_report(monkeypatch):
    args = generated("mixed", n=22, count=40)

    def broken(*_):
        raise RuntimeError("injected adaptive policy failure")

    monkeypatch.setattr(AdaptiveParser, "_next_mode", staticmethod(broken))
    audit = {}
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == encoded(legacy.scan(*args))
    for key in ("timestamp", "positive"):
        a = audit[key]
        check_audit(a)
        assert a["policy_faults"] == 1 and a["mode"] == "fault-bypass"


@pytest.mark.parametrize(
    "case", ["bad-timestamp", "early", "late-roster", "duplicate", "symbol", "nonfinite", "bad-ohlc", "zero-volume"]
)
def test_refuses_original_invalid_cases(case):
    cfg, r, b = generated("mixed", n=22, count=40)
    rs, bs = rows(r), rows(b)
    if case == "bad-timestamp":
        bs[-1][-1] = bs[-1][0] + "T24:00:00Z"
    elif case == "early":
        bs[-1][-1] = bs[-1][0] + "T06:59:59Z"
    elif case == "late-roster":
        rs[-1][-1] = rs[-1][0] + "T10:00:01Z"
    elif case == "duplicate":
        bs.append(bs[-1])
    elif case == "symbol":
        rs[-1][1] = "bad"
    elif case == "nonfinite":
        bs[-1][7] = "NaN"
    elif case == "bad-ohlc":
        bs[-1][4] = "999"
    elif case == "zero-volume":
        bs[-1][6] = "0"
    args = (cfg, raw(s.ROSTER, rs), raw(s.BARS, bs))
    with pytest.raises(ValueError) as ref:
        legacy.scan(*args)
    with pytest.raises(type(ref.value)) as got:
        s.scan(*args, experimental_input_adaptive=True)
    assert str(got.value) == str(ref.value)


def test_late_missing_and_status_preserved_with_no_payload_parse():
    cfg, r, b = generated("reverse", n=22, count=40)
    rs, bs = rows(r), rows(b)
    day = cfg["sessions"][-1]
    for row in rs:
        if row[:2] == [day, "600102"]:
            row[3] = "suspended"
    for row in bs:
        if row[:2] == [day, "600101"]:
            row[-1] = day + "T10:00:01Z"
            row[2:9] = ["NOT AVAILABLE"] * 7
        if row[:2] == [day, "600102"]:
            row[2:9] = ["SUSPENDED"] * 7
    args = (cfg, raw(s.ROSTER, rs), raw(s.BARS, bs))
    assert encoded(s.scan(*args, experimental_input_adaptive=True)) == encoded(legacy.scan(*args))


def test_new_scan_state_not_shared_and_native_explicit_optional():
    pytest.importorskip("_evo_rank_native")
    args = generated("repeated", count=100)
    audit1 = {}
    audit2 = {}
    a = s.scan(*args, experimental_input_adaptive=True, input_audit=audit1)
    s.scan(*generated("entropy", count=100), experimental_input_adaptive=True)
    b = s.scan(*args, experimental_input_adaptive=True, input_audit=audit2)
    assert encoded(a) == encoded(b) and audit1 == audit2
    native = InstalledRankBackend(s._percentiles, min_rows=0)
    got = s.scan(*args, experimental_input_adaptive=True, rank_batch=native.rank)
    assert encoded(got) == encoded(a) and native.native_columns == 156


def test_conflicting_policy_rejected():
    with pytest.raises(ValueError, match="choose only one"):
        s.scan(*generated("repeated", count=20), experimental_input_cache=True, experimental_input_adaptive=True)


def normalize_loaded(x):
    sess, roster, visible, late = x
    return (
        sess,
        roster,
        {
            day: {sym: (b.opening, b.high, b.low, b.close, b.volume, b.amount, b.upper) for sym, b in group.items()}
            for day, group in visible.items()
        },
        dict(late),
    )


@pytest.mark.parametrize("mode", ["repeated", "entropy", "mixed", "reverse"])
def test_all_loaded_fields_exact(mode):
    args = generated(mode, count=220)
    want = normalize_loaded(legacy._load(*args))
    assert normalize_loaded(s._load(*args, experimental_input_cache=True)) == want
    assert normalize_loaded(s._load(*args, experimental_input_adaptive=True)) == want


def test_setup_failure_falls_back_before_any_input_row(monkeypatch):
    def broken(*_a, **_kw):
        raise RuntimeError("injected setup-only failure")

    monkeypatch.setattr(AdaptiveMarketChecks, "__init__", broken)
    args = generated("mixed", count=40)
    audit = {}
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == encoded(legacy.scan(*args))
    assert audit == {"policy": "legacy", "adaptive_setup_fallback": True}


def test_failed_optional_diagnostic_does_not_change_report(monkeypatch):
    def broken(*_):
        raise RuntimeError("injected diagnostic-only failure")

    monkeypatch.setattr(AdaptiveMarketChecks, "audit", broken)
    args = generated("mixed", count=40)
    audit = {}
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == encoded(legacy.scan(*args))
    assert audit == {"policy": "adaptive/1", "audit_unavailable": True}


def test_setup_domain_error_is_not_hidden(monkeypatch):
    def broken(*_a, **_kw):
        raise ValueError("validation error not policy fault")

    monkeypatch.setattr(AdaptiveMarketChecks, "__init__", broken)
    with pytest.raises(ValueError, match="validation error not policy fault"):
        s.scan(*generated("mixed", count=40), experimental_input_adaptive=True)


def test_reused_audit_collector_replaced_on_fallback_and_cleared_on_invalid_scan(monkeypatch):
    args = generated("mixed", count=40)
    audit = {"older": "stale"}
    expected = encoded(legacy.scan(*args))
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == expected
    assert "timestamp" in audit and "older" not in audit

    def broken(*_a, **_kw):
        raise RuntimeError("injected setup-only failure")

    monkeypatch.setattr(AdaptiveMarketChecks, "__init__", broken)
    assert encoded(s.scan(*args, experimental_input_adaptive=True, input_audit=audit)) == expected
    assert audit == {"policy": "legacy", "adaptive_setup_fallback": True}
    cfg, r, b = args
    invalid = {**cfg, "as_of": "invalid"}
    with pytest.raises(ValueError):
        s.scan(invalid, r, b, experimental_input_adaptive=True, input_audit=audit)
    assert audit == {}
