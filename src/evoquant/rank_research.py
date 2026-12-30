"""Fixed-horizon cross-sectional rank diagnostics for aligned portfolio snapshots."""

from decimal import Decimal
from itertools import pairwise
from math import fsum, sqrt

WINDOW = 20
HORIZON = 5
NAMES = ("momentum_5", "momentum_10", "momentum_20", "near_high", "low_downside", "reversal_5")
MAX_CORRELATION = 0.75


def _rank(values):
    """Centered unit-length midranks, or None for a constant cross-section."""
    # Twice the centered midrank in O(n log n), including tied values.
    ordered = sorted(range(len(values)), key=values.__getitem__)
    centered = [0] * len(values)
    i = 0
    while i < len(values):
        j = i + 1
        while j < len(values) and values[ordered[j]] == values[ordered[i]]:
            j += 1
        for position in ordered[i:j]:
            centered[position] = i + j - len(values)
        i = j
    length = sqrt(sum(x * x for x in centered))
    return [x / length for x in centered] if length else None


def _dot(left, right):
    return fsum(x * y for x, y in zip(left, right, strict=True))


def _features(bars, entry):
    closes = [b.close for b in bars[entry - WINDOW - 1 : entry]]
    return close_features(closes)


def close_features(closes):
    m5, m10, m20 = (closes[-1] / closes[-1 - n] - 1 for n in (5, 10, 20))
    downside = sum(min(Decimal(0), b / a - 1) ** 2 for a, b in pairwise(closes))
    return m5, m10, m20, closes[-1] / max(closes) - 1, -downside, -m5


def _samples(series, start, end):
    rows = []
    for entry in range(start + WINDOW + 1, end - HORIZON, HORIZON):
        if not all(b[entry].tradable and b[entry + HORIZON].tradable for b in series):
            continue
        target = _rank([b[entry + HORIZON].open / b[entry].open - 1 for b in series])
        columns = zip(*[_features(b, entry) for b in series], strict=True)
        rows.append(([_rank(c) for c in columns], target))
    return rows


def _ic(rows, indices):
    scores = []
    for features, target in rows:
        if not indices or target is None or any(features[i] is None for i in indices):
            continue
        signal = _rank([fsum(x) for x in zip(*(features[i] for i in indices), strict=True)])
        if signal is not None:
            scores.append(_dot(signal, target))
    return {"periods": len(scores), "mean_rank_ic": round(fsum(scores) / len(scores), 8) if scores else None}


def factor_audit(assets, train_end, test_start, test_end):
    """Select on completed training labels only. Boundaries are exclusive on the right."""
    series = [asset.snapshot.bars for asset in assets]
    if len(series) < 3 or not 0 < train_end < test_start < test_end <= len(series[0]):
        raise ValueError("need three assets, ordered windows and a purge gap")
    days = [b.day for b in series[0]]
    if any([b.day for b in bars] != days for bars in series[1:]):
        raise ValueError("unaligned sessions")
    train = _samples(series, 0, train_end)
    test = _samples(series, test_start, test_end)
    return audit_samples(train, test, days, train_end, test_start, test_end)


def audit_samples(train, test, days, train_end, test_start, test_end):
    metrics = [_ic(train, [i]) for i in range(len(NAMES))]
    selected, decisions = [], {}
    for i in sorted(range(len(NAMES)), key=lambda i: (-(metrics[i]["mean_rank_ic"] or 0), NAMES[i])):
        if metrics[i]["periods"] < 12 or metrics[i]["mean_rank_ic"] <= 0:
            decisions[NAMES[i]] = "insufficient_or_nonpositive"
            continue
        for j in selected:
            corr = [abs(_dot(row[i], row[j])) for row, _ in train if row[i] and row[j]]
            if len(corr) < 12 or fsum(corr) / len(corr) >= MAX_CORRELATION:
                decisions[NAMES[i]] = "redundant_or_low_overlap:" + NAMES[j]
                break
        else:
            decisions[NAMES[i]] = "selected"
            selected.append(i)
    return {
        "train_last": str(days[train_end - 1]),
        "test_first": str(days[test_start]),
        "test_last": str(days[test_end - 1]),
        "selected": [NAMES[i] for i in selected],
        "decisions": decisions,
        "training": dict(zip(NAMES, metrics, strict=True)),
        "holdout": {name: _ic(test, [i]) for i, name in enumerate(NAMES)},
        "basket_holdout": _ic(test, selected),
    }
