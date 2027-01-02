"""Explicit offline rank adapter. No native import on the default path."""
from dataclasses import dataclass
from math import isfinite


@dataclass
class RankBatch:
    strict: bool = False
    calls: int = 0
    fallbacks: int = 0

    sector_calls: int = 0

    def sector_features(self, market, members, policy):
        try:
            import evo_rank

            if evo_rank.API_VERSION != 1 or len(members) > 2**20:
                raise ValueError("sector API or dimensions")
            result = evo_rank.sector_batch(market, members, policy)
            if not evo_rank.valid_sectors(result, len(members)):
                raise ValueError("invalid sector response")
        except (ImportError, OSError, AttributeError, ValueError, TypeError, RuntimeError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return None
        self.sector_calls += 1
        return result

    def __call__(self, rows, width, reference):
        columns = [[row[2][k] for row in rows] for k in range(width)]
        try:
            import evo_rank

            if evo_rank.API_VERSION != 1 or width > 256 or len(rows) * width > 2**20:
                raise ValueError("rank API or dimensions")
            if not evo_rank.valid_columns(columns, width, len(rows), False):
                raise TypeError("unsupported scalar")
            result = evo_rank.percentiles(columns)
            if not evo_rank.valid_columns(result, width, len(rows), True):
                raise ValueError("invalid rank response")
        except (ImportError, OSError, AttributeError, ValueError, TypeError, RuntimeError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return [reference(col) for col in columns]
        self.calls += 1
        return result


def fit_candidate(samples):
    """Numerical experiment only. Returns no orders or calibrated probabilities."""
    import math
    import sys

    import evo_rank

    from .market_scan import FEATURES

    if evo_rank.API_VERSION != 1 or not 0 < len(samples) <= 2**20 // len(FEATURES):
        raise ValueError("training API or dimensions")
    if any(len(f.ranks) != len(FEATURES) or type(y) is not int or y not in (0, 1)
           or any(type(r) is not float for r in f.ranks) for f, y in samples):
        raise ValueError("invalid training input")
    labels = [y for _, y in samples]
    base = sum(labels) / len(labels)
    if not 0 < base < 1:
        raise ValueError("both classes required")
    initial = math.log(base / (1 - base))
    result = evo_rank.fit([f.ranks for f, _ in samples], labels, initial, sys.version_info >= (3, 12))
    if len(result) != len(FEATURES) + 1 or not all(map(isfinite, result)):
        raise ValueError("invalid training output")
    return result, base


@dataclass
class TrainingShadow:
    calls: int = 0
    differences: int = 0
    errors: int = 0

    def compare(self, samples, expected):
        self.calls += 1
        try:
            actual = fit_candidate(samples)
            if actual != expected:
                self.differences += 1
        except (ImportError, AttributeError, OSError, TypeError, RuntimeError, ValueError, OverflowError):
            self.errors += 1


@dataclass
class NativeModel:
    """Per-scan numerical backend. The host controls time splits and eligibility."""
    strict: bool = False
    fits: int = 0
    calibrations: int = 0
    batches: int = 0
    fallbacks: int = 0

    evaluations: int = 0

    def daily_hits(self, days):
        try:
            import evo_rank

            if evo_rank.API_VERSION != 1 or sum(map(len, days)) > 2**20:
                raise ValueError("holdout API or size")
            result = evo_rank.daily_hits(days)
            if type(result) is not list or len(result) != len(days):
                raise ValueError("holdout dimensions")
            for day, triple in zip(days, result, strict=True):
                if type(triple) is not tuple or len(triple) != 3 or any(type(x) is not int for x in triple):
                    raise ValueError("invalid holdout counts")
                a, b, total = triple
                n = min(len(day), 5)
                if (not 0 <= total <= len(day) or min(a, b) < max(0, total + n - len(day))
                        or max(a, b) > min(total, n)):
                    raise ValueError("inconsistent holdout counts")
        except (ImportError, AttributeError, OSError, TypeError, RuntimeError, ValueError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return None
        self.evaluations += 1
        return result

    def fit(self, samples, reference):
        try:
            result = fit_candidate(samples)
        except (ImportError, AttributeError, OSError, TypeError, RuntimeError, ValueError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return reference(samples)
        self.fits += 1
        return result

    def predict(self, weights, features, reference):
        import sys
        try:
            import evo_rank
            if evo_rank.API_VERSION != 1 or len(features) * (len(weights) - 1) > 2**20:
                raise ValueError("prediction API or size")
            result = evo_rank.predict(weights, [f.ranks for f in features], sys.version_info >= (3, 12))
            if len(result) != len(features) or not all(type(p) is float and 0 <= p <= 1 for p in result):
                raise ValueError("invalid probability response")
        except (ImportError, AttributeError, OSError, TypeError, RuntimeError, ValueError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return [reference(weights, f) for f in features]
        self.batches += 1
        return result

    def calibrate(self, samples, scores):
        try:
            import evo_rank
            if evo_rank.API_VERSION != 1 or len(samples) > 2**20:
                raise ValueError("calibration API or size")
            days = {}
            rows = [(days.setdefault(day, len(days)), score, label)
                    for (day, _, label), score in zip(samples, scores, strict=True)]
            rates, counts, dates = evo_rank.calibrate(rows)
            if (not len(rates) == len(counts) == len(dates) == 5 or sum(counts) != len(rows)
                    or any(not 0 <= d <= min(n, len(days)) or (p is None) != (n < 20 or d < 5)
                           or p is not None and not 0 < p < 1
                           for p, n, d in zip(rates, counts, dates, strict=True))):
                raise ValueError("invalid calibration response")
        except (ImportError, AttributeError, OSError, TypeError, RuntimeError, ValueError, OverflowError):
            self.fallbacks += 1
            if self.strict:
                raise
            return None
        self.calibrations += 1
        return rates, counts, dates
