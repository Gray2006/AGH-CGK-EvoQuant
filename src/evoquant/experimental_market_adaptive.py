"""Experimental, scan-local admission for pure existing validation parsers.

Only already-validated immutable CSV strings influence the computational route.
No financial labels, future row inspection, secondary scan, report changes,
external data, or persistence. Fault recovery wraps policy transitions alone,
never domain parser exceptions or a native in-process call.
"""

from functools import lru_cache, partial

from .experimental_market_input import MAX_NUMBERS, MAX_SESSIONS, MAX_STAMPS, MAX_SYMBOLS

PROBE_CALLS = 512
CACHED_CALLS = 4096
BYPASS_CALLS = 8192
ENTER_HIT_PERCENT = 60
EXIT_HIT_PERCENT = 35


class AdaptiveParser:
    """A bounded deterministic online gate around one pure parser."""

    __slots__ = (
        "_admissions",
        "_bypass_calls",
        "_bypass_windows_entered",
        "_cache",
        "_calls",
        "_delegate",
        "_fault_bypass_calls",
        "_faults",
        "_hits",
        "_misses",
        "_mode",
        "_parser",
        "_probes",
        "_remaining",
        "_unclassified",
        "_window_hits_start",
        "_window_size",
    )

    def __init__(self, parser, maxsize):
        self._parser = parser
        self._cache = lru_cache(maxsize=maxsize)(parser)
        self._delegate = self._cache
        self._mode = "probe"
        self._window_size = self._remaining = PROBE_CALLS
        self._window_hits_start = 0
        self._calls = self._hits = self._misses = self._bypass_calls = 0
        self._unclassified = self._faults = self._fault_bypass_calls = 0
        self._probes = 1
        self._admissions = self._bypass_windows_entered = 0

    def __call__(self, value):
        # The existing validator owns all domain exceptions. It is called
        # exactly once per uncached value; an exception is never retried.
        result = self._delegate(value)
        self._calls += 1
        if self._mode == "fault-bypass":
            self._fault_bypass_calls += 1
            return result
        self._remaining -= 1
        if self._remaining == 0:
            try:
                self._advance()
            except Exception:  # noqa: BLE001 - optional policy/diagnostic must not alter validated data
                # Policy-only failure after a successful validation. Return
                # the already parsed result without redoing/skipping the row.
                self._fault()
        return result

    @staticmethod
    def _next_mode(mode, hits, calls):
        if mode == "bypass":
            return "probe"
        if mode == "probe":
            return "cached" if hits * 100 >= calls * ENTER_HIT_PERCENT else "bypass"
        if mode == "cached":
            return "bypass" if hits * 100 < calls * EXIT_HIT_PERCENT else "cached"
        raise RuntimeError("invalid adaptive policy state")

    def _advance(self):
        # All potentially failing policy operations precede the simple state
        # commit. Counters count successful validations, not failed misses.
        mode = self._mode
        calls = self._window_size
        if mode == "bypass":
            hits = 0
        else:
            hits = self._cache.cache_info().hits - self._window_hits_start
            if not 0 <= hits <= calls:
                raise RuntimeError("invalid adaptive hit counters")
        next_mode = self._next_mode(mode, hits, calls)
        if next_mode not in ("probe", "cached", "bypass"):
            raise RuntimeError("invalid adaptive route")
        if next_mode in ("probe", "bypass"):
            self._cache.cache_clear()
        new_start_hits = self._cache.cache_info().hits
        # Commit only after the policy decision and cache management succeed.
        if mode == "bypass":
            self._bypass_calls += calls
        else:
            self._hits += hits
            self._misses += calls - hits
        if next_mode == "probe":
            self._probes += 1
        if mode == "probe" and next_mode == "cached":
            self._admissions += 1
        if next_mode == "bypass":
            self._bypass_windows_entered += 1
        self._mode = next_mode
        if next_mode == "bypass":
            self._delegate = self._parser
            self._remaining = self._window_size = BYPASS_CALLS
        else:
            self._delegate = self._cache
            self._remaining = self._window_size = PROBE_CALLS if next_mode == "probe" else CACHED_CALLS
        self._window_hits_start = new_start_hits

    def _fault(self):
        self._unclassified += self._window_size
        self._faults = 1
        self._mode = "fault-bypass"
        self._delegate = self._parser
        self._remaining = 0
        try:
            self._cache.cache_clear()
        except Exception:  # noqa: BLE001, S110 - best-effort invalidated cache cleanup
            # Do not retry the parser or block the validated current value.
            pass

    def audit(self):
        hits, misses, bypass, unknown = self._hits, self._misses, self._bypass_calls, self._unclassified
        current = self._window_size - self._remaining
        if self._mode == "bypass":
            bypass += current
        elif self._mode in ("probe", "cached"):
            try:
                h = self._cache.cache_info().hits - self._window_hits_start
                if not 0 <= h <= current:
                    raise RuntimeError("invalid adaptive audit counters")
            except Exception:  # noqa: BLE001 - optional policy/diagnostic must not alter validated data
                unknown += current
            else:
                hits += h
                misses += current - h
        try:
            info = self._cache.cache_info()
            cap, used = info.maxsize, info.currsize
        except Exception:  # noqa: BLE001 - optional policy/diagnostic must not alter validated data
            cap, used = None, None
        return {
            "mode": self._mode,
            "successful_calls": self._calls,
            "cache_hits": hits,
            "cache_misses": misses,
            "bypass_calls": bypass,
            "fault_bypass_calls": self._fault_bypass_calls,
            "unclassified_calls": unknown,
            "policy_faults": self._faults,
            "probe_windows": self._probes,
            "admissions": self._admissions,
            "bypass_windows_entered": self._bypass_windows_entered,
            "cache_maxsize": cap,
            "cache_currsize": used,
        }


class AdaptiveMarketChecks:
    def __init__(self, sessions, as_of, *, stamp, symbol, number, cutoff):
        if not 1 <= len(sessions) <= MAX_SESSIONS:
            raise ValueError("invalid adaptive session count")
        self.stamp = AdaptiveParser(stamp, MAX_STAMPS)
        self.symbol = lru_cache(maxsize=MAX_SYMBOLS)(symbol)
        self.positive = AdaptiveParser(partial(number, positive=True), MAX_NUMBERS)
        self.cutoff = {day: cutoff(day, as_of) for day in sessions}.__getitem__
        self.close = {day: stamp(day + "T07:00:00Z") for day in sessions}.__getitem__

    def optional_positive(self, value):
        return None if value == "" else self.positive(value)

    def audit(self):
        return {
            "policy": "adaptive/1",
            "timestamp": self.stamp.audit(),
            "positive": self.positive.audit(),
            "symbol": self.symbol.cache_info()._asdict(),
        }
