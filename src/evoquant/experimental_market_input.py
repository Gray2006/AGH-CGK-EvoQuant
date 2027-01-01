"""Bounded, scan-local validation cache using the existing exact parsers.

No data, time interpretation, missing-value policy or report format changes.
A new instance is created for each explicitly opted-in input load. No
global cache, state, network or persistent user data. Cache only successful
validations on immutable CSV strings; exceptions remain exceptions.
"""

from functools import lru_cache, partial

MAX_STAMPS = 4096
MAX_SYMBOLS = 6500
MAX_NUMBERS = 8192
MAX_SESSIONS = 120


class CachedMarketChecks:
    def __init__(self, sessions, as_of, *, stamp, symbol, number, cutoff):
        if not 1 <= len(sessions) <= MAX_SESSIONS:
            raise ValueError("invalid cached session count")
        self.stamp = lru_cache(maxsize=MAX_STAMPS)(stamp)
        self.symbol = lru_cache(maxsize=MAX_SYMBOLS)(symbol)
        self.positive = lru_cache(maxsize=MAX_NUMBERS)(partial(number, positive=True))
        # Bounds already validated by existing _config; these immutable
        # per-session values are identical for every row in that session.
        cutoff_by_session = {day: cutoff(day, as_of) for day in sessions}
        close_by_session = {day: stamp(day + "T07:00:00Z") for day in sessions}
        self.cutoff = cutoff_by_session.__getitem__
        self.close = close_by_session.__getitem__

    def optional_positive(self, value):
        # Existing _num(..., optional=True, positive=True) treats only "" as
        # absent, and otherwise applies the exact same positive parser.
        return None if value == "" else self.positive(value)

    def cache_info(self):
        return {
            "timestamp": self.stamp.cache_info()._asdict(),
            "symbol": self.symbol.cache_info()._asdict(),
            "positive": self.positive.cache_info()._asdict(),
        }
