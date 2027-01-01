"""Point-in-time cross-sectional China A-share research and sector-aware screening.

Local declared data only. No live orders, no promise of price/return, no opaque
model calls. A complete independently obtained roster and daily panel are needed
for actual full-market coverage; a sample never becomes a market-wide claim.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path

from .report import digest, encoded

SCHEMA = "evoquant.market-scan-input/1"
REPORT = "evoquant.market-scan-report/1"
ROSTER = ("session", "symbol", "sector", "status", "known_at")
BARS = ("session", "symbol", "open", "high", "low", "close", "volume", "amount", "upper_price", "available_at")
FEATURES = (
    "day_return",
    "momentum5",
    "momentum10",
    "volume_ratio",
    "liquidity",
    "close_location",
    "volatility5",
    "sector_return",
    "sector_breadth",
    "sector_limit_rate",
    "sector_relative",
    "stock_relative",
    "market_breadth",
)
TARGETS = ("limit_touch", "limit_close", "intraday_ge5", "close_ge5")
MAX_ROWS = 800_000
MAX_SYMBOLS = 6500
MAX_SESSIONS = 120
MIN_PEERS = 3
MIN_COVERAGE = 0.95
MIN_SECTOR_COVERAGE = 0.8
# Equal weights not assumed; volatility is a risk penalty, not expected return.
FALLBACK_WEIGHTS = {
    "limit_touch": (0.16, 0.08, 0.06, 0.12, 0.05, 0.07, -0.04, 0.11, 0.08, 0.11, 0.07, 0.04, 0.01),
    "limit_close": (0.10, 0.10, 0.08, 0.08, 0.06, 0.15, -0.08, 0.10, 0.08, 0.10, 0.07, 0.04, 0.02),
    "intraday_ge5": (0.13, 0.13, 0.08, 0.13, 0.06, 0.07, -0.04, 0.10, 0.08, 0.04, 0.07, 0.05, 0.02),
    "close_ge5": (0.08, 0.15, 0.12, 0.09, 0.07, 0.12, -0.08, 0.09, 0.08, 0.04, 0.06, 0.05, 0.02),
}


def _stamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("explicit canonical UTC timestamp required")
    return datetime.fromisoformat(value)


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("canonical session date required")
    return value


def _fields(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError(f"expected exactly {keys}")


def _symbol(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:00\d{4}|30[01]\d{3}|60\d{4}|68[89]\d{3}|[48]\d{5}|92\d{4})", value
    ):
        raise ValueError("expected six-digit A-share identifier")
    return value


def _scope(symbol, mode):
    return mode == "all" or symbol.startswith(("00", "60"))


def _num(value, *, optional=False, positive=False):
    if optional and value == "":
        return None
    if not isinstance(value, str) or len(value) > 24 or not re.fullmatch(r"\d+(?:\.\d{1,8})?", value):
        raise ValueError("bounded decimal input required")
    x = float(value)
    if not math.isfinite(x) or x > 1e15 or (positive and x <= 0):
        raise ValueError("invalid numeric observation")
    return x


def _read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("bounded regular input file required")
    return path.read_bytes()


def _rows(raw, fields):
    if len(raw) > 160 * 1024 * 1024:
        raise ValueError("CSV too large")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(next(reader, [])) != fields:
        raise ValueError(f"expected CSV header: {','.join(fields)}")
    for n, row in enumerate(reader, 1):
        if n > MAX_ROWS or len(row) != len(fields):
            raise ValueError("CSV row count or width invalid")
        yield row


@dataclass(frozen=True, slots=True)
class Bar:
    opening: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    upper: float | None


@dataclass(frozen=True, slots=True)
class Feature:
    symbol: str
    sector: str
    raw: tuple[float, ...]
    ranks: tuple[float, ...]


def _config(value, *, min_sessions=11):
    _fields(value, ("schema", "as_of", "sessions", "scope", "dataset_kind", "source", "roster_source"))
    if (
        value["schema"] != SCHEMA
        or value["scope"] not in ("mainboard", "all")
        or value["dataset_kind"] not in ("declared_full", "sample", "synthetic")
    ):
        raise ValueError("invalid market scan configuration")
    sessions = value["sessions"]
    if not isinstance(sessions, list) or not min_sessions <= len(sessions) <= MAX_SESSIONS:
        raise ValueError(f"{min_sessions}..120 declared exchange sessions required")
    if sessions != sorted({_day(x) for x in sessions}):
        raise ValueError("sessions must be unique and increasing")
    as_of = _stamp(value["as_of"])
    for s in sessions:
        if _stamp(s + "T07:00:00Z") > as_of:
            raise ValueError("unfinished or future sessions not allowed")
    for key in ("source", "roster_source"):
        if type(value[key]) is not str or not value[key].strip() or len(value[key]) > 300:
            raise ValueError("source and point-in-time roster provenance required")
    return sessions, as_of


def _cutoff(day, as_of):
    # Declared daily research cutoff 18:00 China time, or earlier explicit as_of.
    return min(as_of, _stamp(day + "T10:00:00Z"))


def _load(
    config,
    roster_raw,
    price_raw,
    *,
    min_sessions=11,
    experimental_input_cache=False,
    experimental_input_adaptive=False,
    input_audit=None,
):
    # The optional caller-owned collector is a new scan snapshot, never
    # cumulative state. A failed scan also leaves no stale old diagnostics.
    if input_audit is not None:
        input_audit.clear()
    sessions, as_of = _config(config, min_sessions=min_sessions)
    if experimental_input_cache and experimental_input_adaptive:
        raise ValueError("choose only one experimental input policy")
    checks = None
    adaptive_setup_fallback = False
    if experimental_input_adaptive:
        try:
            from .experimental_market_adaptive import AdaptiveMarketChecks

            checks = AdaptiveMarketChecks(sessions, as_of, stamp=_stamp, symbol=_symbol, number=_num, cutoff=_cutoff)
        except (ImportError, OSError, RuntimeError):
            # Setup-only failure before any input row is processed. Do not
            # catch ValueError/domain validation failures or reparse rows.
            adaptive_setup_fallback = True
    elif experimental_input_cache:
        from .experimental_market_input import CachedMarketChecks

        checks = CachedMarketChecks(sessions, as_of, stamp=_stamp, symbol=_symbol, number=_num, cutoff=_cutoff)
    if checks is not None:
        parse_stamp, parse_symbol = checks.stamp, checks.symbol
        get_cutoff, get_close = checks.cutoff, checks.close
        positive, optional_positive = checks.positive, checks.optional_positive
    else:
        # Legacy Python parsers remain default, with no experimental cache.
        from functools import partial

        parse_stamp, parse_symbol = _stamp, _symbol

        def get_cutoff(day):
            return _cutoff(day, as_of)

        def get_close(day):
            return _stamp(day + "T07:00:00Z")

        positive = partial(_num, positive=True)
        optional_positive = partial(_num, optional=True, positive=True)
    roster = {x: {} for x in sessions}
    for day, symbol, sector, status, known_at in _rows(roster_raw, ROSTER):
        parse_symbol(symbol)
        if day not in roster or symbol in roster[day] or len(roster[day]) >= MAX_SYMBOLS:
            raise ValueError("out-of-calendar, duplicate, or oversized roster")
        if not sector.strip() or len(sector) > 80 or status not in ("normal", "st", "suspended", "inactive"):
            raise ValueError("invalid point-in-time sector or status")
        if parse_stamp(known_at) > get_cutoff(day):
            raise ValueError("roster membership not known by decision cutoff")
        roster[day][symbol] = (sector, status)
    if any(not x for x in roster.values()):
        raise ValueError("declared calendar session without point-in-time roster")
    visible = {x: {} for x in sessions}
    seen = {x: set() for x in sessions}
    late = defaultdict(int)
    for day, symbol, op, hi, lo, cl, volume, amount, upper, stamp in _rows(price_raw, BARS):
        parse_symbol(symbol)
        if day not in roster or symbol not in roster[day] or symbol in seen[day]:
            raise ValueError("price observation outside declared roster or duplicate")
        seen[day].add(symbol)
        arrival = parse_stamp(stamp)
        if arrival < get_close(day):
            raise ValueError("close observation published before close")
        if arrival > get_cutoff(day):
            late[day] += 1
            continue  # Do not parse unavailable price payloads or use them in features.
        if roster[day][symbol][1] != "normal":
            continue
        op, hi, lo, cl = (positive(x) for x in (op, hi, lo, cl))
        volume, amount = positive(volume), positive(amount)
        upper = optional_positive(upper)
        if not lo <= min(op, cl) <= max(op, cl) <= hi or (upper is not None and hi > upper + 1e-8):
            raise ValueError("inconsistent observation OHLC or declared upper limit")
        visible[day][symbol] = Bar(op, hi, lo, cl, volume, amount, upper)
    if input_audit is not None:
        if adaptive_setup_fallback:
            input_audit.update({"policy": "legacy", "adaptive_setup_fallback": True})
        elif experimental_input_adaptive:
            try:
                diagnostic = checks.audit()
            except Exception:  # noqa: BLE001 - optional diagnostic cannot alter financial output
                # A lost optional diagnostic must not alter financial output.
                diagnostic = {"policy": "adaptive/1", "audit_unavailable": True}
            input_audit.update(diagnostic)
        elif experimental_input_cache:
            input_audit.update({"policy": "cached/1", **checks.cache_info()})
        else:
            input_audit.update({"policy": "legacy"})
    return sessions, roster, visible, late


def _percentiles(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[i]] == values[order[j]]:
            j += 1
        p = (i + j - 1) / (2 * max(1, len(order) - 1)) if len(order) > 1 else 0.5
        for k in order[i:j]:
            ranks[k] = p
        i = j
    return ranks


def _market_features(config, sessions, roster, data, late, *, observer=None, observe_dates=(), rank_batch=None):
    histories = {}
    daily, coverage, sector_reports = {}, {}, {}
    for ix, day in enumerate(sessions):
        universe = {
            s: sec for s, (sec, status) in roster[day].items() if status == "normal" and _scope(s, config["scope"])
        }
        expected = defaultdict(int)
        for sec in universe.values():
            expected[sec] += 1
        bars = {s: data[day][s] for s in sorted(universe) if s in data[day]}
        cov = len(bars) / len(universe) if universe else 0
        # A formally complete roster is a declaration, not independently certified.
        coverage[day] = {
            "expected": len(universe),
            "observed": len(bars),
            "missing": len(universe) - len(bars),
            "late_rows": late.get(day, 0),
            "coverage": round(cov, 6),
            "feature_ready": 0,
        }
        # Only consecutive market sessions count; gaps, suspension and roster exits reset warmup.
        returns = {}
        basics = {}
        groups = defaultdict(list)
        for s, b in bars.items():
            previous, history = histories.get(s, (-2, deque(maxlen=11)))
            if previous != ix - 1:
                history = deque(maxlen=11)
            history.append(b)
            histories[s] = (ix, history)
            if len(history) >= 2:
                r = b.close / history[-2].close - 1
                returns[s] = r
                groups[universe[s]].append(s)
            if len(history) == 11:
                h = list(history)
                pct = [v.close / u.close - 1 for u, v in zip(h[-6:-1], h[-5:], strict=True)]
                mean = sum(pct) / 5
                vol = math.sqrt(sum((x - mean) ** 2 for x in pct) / 5)
                basics[s] = (
                    returns[s],
                    b.close / h[-6].close - 1,
                    b.close / h[0].close - 1,
                    b.volume / (sum(x.volume for x in h[-6:-1]) / 5),
                    math.log1p(b.amount),
                    (b.close - b.low) / (b.high - b.low) if b.high > b.low else 0.5,
                    vol,
                )
        # Keep histories bounded to last observed session; no delisted-state growth.
        histories = {s: v for s, v in histories.items() if v[0] == ix}
        n_market = len(returns)
        market_sum, market_up = sum(returns.values()), sum(v > 0 for v in returns.values())
        stats = {}
        for sec, members in groups.items():
            n = len(members)
            total = sum(returns[s] for s in members)
            up = sum(returns[s] > 0 for s in members)
            known_limits = sum(bars[s].upper is not None for s in members)
            touched = sum(bars[s].upper is not None and bars[s].high >= bars[s].upper - 1e-8 for s in members)
            stats[sec] = (n, total, up, known_limits, touched)
        rows = []
        # Unknown sector peers are not zero, and this sector cannot be scored.
        for s, base in basics.items():
            sec = universe[s]
            n, total, up, limit_n, touched = stats[sec]
            b = bars[s]
            self_limit = b.upper is not None
            self_touch = self_limit and b.high >= b.upper - 1e-8
            peers = n - 1
            if (
                cov < MIN_COVERAGE
                or n_market < 4
                or n_market / len(universe) < 0.9
                or peers < MIN_PEERS
                or peers / max(1, expected[sec] - 1) < MIN_SECTOR_COVERAGE
                or limit_n - self_limit < MIN_PEERS
                or (limit_n - self_limit) / peers < MIN_SECTOR_COVERAGE
            ):
                continue
            peer_return = (total - returns[s]) / peers
            peer_breadth = (up - (returns[s] > 0)) / peers
            peer_limit = (touched - self_touch) / (limit_n - self_limit)
            market_return = (market_sum - returns[s]) / (n_market - 1)
            market_breadth = (market_up - (returns[s] > 0)) / (n_market - 1)
            rows.append(
                (
                    s,
                    sec,
                    (
                        *base,
                        peer_return,
                        peer_breadth,
                        peer_limit,
                        peer_return - market_return,
                        returns[s] - peer_return,
                        market_breadth,
                    ),
                )
            )
        # Cross-section normalized per session, within requested board scope.
        rows.sort(key=lambda x: x[0])
        if rows:
            if rank_batch is None:
                ranks = [_percentiles([r[2][k] for r in rows]) for k in range(len(FEATURES))]
            else:
                ranks = rank_batch([[r[2][k] for r in rows] for k in range(len(FEATURES))])
            # Keep the latest full cross-section, but bounded label-blind samples
            # of historical dates after computing full cross-sectional ranks.
            indices = list(range(len(rows)))
            if day != sessions[-1] and len(indices) > 256:
                indices = sorted(indices, key=lambda i: hashlib.sha256(f"{day}:{rows[i][0]}".encode()).digest())[:256]
            daily[day] = [Feature(rows[i][0], rows[i][1], rows[i][2], tuple(z[i] for z in ranks)) for i in indices]
        else:
            daily[day] = []
        coverage[day]["feature_ready"] = len(rows)
        coverage[day]["feature_coverage"] = round(len(rows) / len(universe), 6) if universe else 0.0
        if observer is not None and day in observe_dates:
            # For a separate full-cross-section rank audit only: transient full daily candidates,
            # no persistent all-date feature table and no change to legacy report /1.
            full = [Feature(r[0], r[1], r[2], tuple(z[i] for z in ranks)) for i, r in enumerate(rows)] if rows else []
            observer(day, full)
        sector_reports[day] = {
            sec: {
                "expected": expected[sec],
                "return_members": n,
                "mean_return": round(total / n, 8),
                "up_breadth": round(up / n, 8),
                "limit_touch_fraction": round(touched / limit_n, 8) if limit_n else None,
            }
            for sec, (n, total, up, limit_n, touched) in sorted(stats.items())
        }
    return daily, coverage, sector_reports


def _labels(symbol, first, following):
    a, b = first.get(symbol), following.get(symbol)
    if not a or not b:
        return None
    # Intraday and close targets are explicitly different. Limit prices are declared
    # by the source, not guessed from a fixed 10% multiplier.
    return {
        "limit_touch": None if b.upper is None else int(b.high >= b.upper - 1e-8),
        "limit_close": None if b.upper is None else int(b.close >= b.upper - 1e-8),
        "intraday_ge5": int(b.high + 1e-8 >= a.close * 1.05),
        "close_ge5": int(b.close + 1e-8 >= a.close * 1.05),
    }


def _sigmoid(z):
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def _predict(weights, feat):
    return _sigmoid(weights[0] + sum(w * (x - 0.5) for w, x in zip(weights[1:], feat.ranks, strict=True)))


def _fit(samples):
    weights = [0.0] * (len(FEATURES) + 1)
    prevalence = sum(y for _, y in samples) / len(samples)
    weights[0] = math.log(prevalence / (1 - prevalence))
    # Fixed hyperparameters, deterministic regularized batch descent, no tuning on holdout.
    for _ in range(60):
        grad = [0.0] * len(weights)
        for feat, y in samples:
            err = _predict(weights, feat) - y
            grad[0] += err
            for k, v in enumerate(feat.ranks, 1):
                grad[k] += err * (v - 0.5)
        for k in range(len(weights)):
            weights[k] -= 0.8 * (grad[k] / len(samples) + (0.02 * weights[k] if k else 0.0))
    return weights, prevalence


def _bucket(score):
    return min(4, int(score * 5))


def _calibrate(weights, calibration):
    counts, hits = [0] * 5, [0] * 5
    dates = [set() for _ in range(5)]
    for day, f, y in calibration:
        k = _bucket(_predict(weights, f))
        counts[k] += 1
        hits[k] += y
        dates[k].add(day)
    date_counts = [len(d) for d in dates]
    rates = [
        (h + 1) / (n + 2) if n >= 20 and d >= 5 else None for h, n, d in zip(hits, counts, date_counts, strict=True)
    ]
    return rates, counts, date_counts


def _evaluate(weights, rates, holdout, base, target):
    errors, base_errors, per_day = [], [], defaultdict(list)
    by_bucket, ranking = defaultdict(list), defaultdict(list)
    for day, f, y in holdout:
        raw = _predict(weights, f)
        p = rates[_bucket(raw)]
        if p is None:
            continue
        errors.append((p - y) ** 2)
        base_errors.append((base - y) ** 2)
        per_day[day].append(((p - y) ** 2, (base - y) ** 2))
        by_bucket[_bucket(raw)].append((p, y))
        ranking[day].append((raw, f.symbol, y, _heuristic(f, target)))
    if not errors:
        return {"coverage": 0.0, "passed": False}
    brier, baseline = sum(errors) / len(errors), sum(base_errors) / len(errors)
    ece = sum(abs(sum(p - y for p, y in group)) for group in by_bucket.values()) / len(errors)
    wins = sum(sum(a for a, _ in vals) < sum(b for _, b in vals) for vals in per_day.values())
    coverage = len(errors) / len(holdout)
    top_daily, heuristic_daily, base_daily = [], [], []
    hits = total = 0
    for records in ranking.values():
        n = min(5, len(records))
        ranked = sorted(records, key=lambda x: (-x[0], x[1]))[:n]
        heuristic = sorted(records, key=lambda x: (-x[3], x[1]))[:n]
        hit = sum(x[2] for x in ranked)
        hits += hit
        total += n
        top_daily.append(hit / n)
        heuristic_daily.append(sum(x[2] for x in heuristic) / n)
        base_daily.append(sum(x[2] for x in records) / len(records))
    top = sum(top_daily) / len(top_daily)
    fallback = sum(heuristic_daily) / len(heuristic_daily)
    holdout_base = sum(base_daily) / len(base_daily)
    return {
        "coverage": round(coverage, 6),
        "brier": round(brier, 8),
        "baseline_brier": round(baseline, 8),
        "ece": round(ece, 8),
        "days_beating_baseline": wins,
        "evaluated_days": len(per_day),
        "qualified_samples": len(errors),
        "top5_hits": hits,
        "top5_selected": total,
        "mean_daily_top5_hit_rate": round(top, 6),
        "mean_daily_heuristic_top5_hit_rate": round(fallback, 6),
        "mean_daily_panel_base_rate": round(holdout_base, 6),
        "passed": coverage >= 0.95
        and brier < baseline
        and ece <= 0.1
        and wins >= math.ceil(0.5 * len(per_day))
        and len(per_day) >= 8
        and top > holdout_base
        and top + 1e-12 >= fallback,
    }


def _training(config, sessions, daily, coverage, data, target):
    # Separate train/calibration/untouched test date blocks. Remove one boundary
    # feature date per split so its next-session label cannot cross the boundary.
    historical = sessions[:-1]
    n = len(historical)
    a, b = int(n * 0.6), int(n * 0.8)
    blocks = (historical[: max(0, a - 1)], historical[a : max(a, b - 1)], historical[b:])
    meta = {
        "target": target,
        "status": "insufficient_history",
        "feature_dates": [list(x) for x in blocks],
        "sample_counts": [],
        "positive_counts": [],
    }
    if config["dataset_kind"] == "sample":
        meta["status"] = "sample_only_no_calibration"
        return meta, None
    if any(len(x) < y for x, y in zip(blocks, (18, 8, 8), strict=True)):
        return meta, None
    next_day = dict(pairwise(sessions))
    groups = []
    for block in blocks:
        collected = []
        for day in block:
            nxt = next_day[day]
            min_count = 1000 if config["scope"] == "mainboard" else 3000
            if (
                coverage[day]["coverage"] < MIN_COVERAGE
                or coverage[nxt]["coverage"] < MIN_COVERAGE
                or coverage[day]["feature_coverage"] < 0.8
                or (
                    config["dataset_kind"] == "declared_full"
                    and min(coverage[day]["expected"], coverage[nxt]["expected"]) < min_count
                )
            ):
                continue
            # Bounded deterministic per-day subsample selected before seeing labels.
            selected = sorted(daily[day], key=lambda f: hashlib.sha256(f"{day}:{f.symbol}".encode()).digest())[:256]
            for f in selected:
                label = _labels(f.symbol, data[day], data[nxt])
                if label is not None and label[target] is not None:
                    collected.append((day, f, label[target]))
        groups.append(collected)
    meta["sample_counts"] = [len(g) for g in groups]
    meta["positive_counts"] = [sum(y for _, _, y in g) for g in groups]
    meta["observed_dates"] = [len({d for d, _, _ in g}) for g in groups]
    if any(
        len({d for d, _, _ in g}) < need or min(sum(y for _, _, y in g), sum(1 - y for _, _, y in g)) < 25
        for g, need in zip(groups, (18, 8, 8), strict=True)
    ):
        meta["status"] = "insufficient_independent_dates_or_classes"
        return meta, None
    train, calibration, holdout = groups
    weights, base = _fit([(f, y) for _, f, y in train])
    rates, counts, date_counts = _calibrate(weights, calibration)
    metrics = _evaluate(weights, rates, holdout, base, target)
    meta.update(
        weights=dict(zip(("intercept", *FEATURES), weights, strict=True)),
        calibration_rates=rates,
        calibration_counts=counts,
        calibration_date_counts=date_counts,
        holdout=metrics,
        base_rate=base,
        status="validated_on_declared_history" if metrics["passed"] else "holdout_gate_failed",
    )
    return meta, (weights, rates) if metrics["passed"] else None


def _heuristic(f, target):
    weights = FALLBACK_WEIGHTS[target]
    terms = [w * (r if w >= 0 else r - 1) for w, r in zip(weights, f.ranks, strict=True)]
    return 100 * sum(terms) / sum(abs(w) for w in weights)


def scan(
    config,
    roster_raw,
    price_raw,
    *,
    experimental_input_cache=False,
    experimental_input_adaptive=False,
    input_audit=None,
    rank_batch=None,
):
    sessions, roster, data, late = _load(
        config,
        roster_raw,
        price_raw,
        experimental_input_cache=experimental_input_cache,
        experimental_input_adaptive=experimental_input_adaptive,
        input_audit=input_audit,
    )
    daily, coverage, sectors = _market_features(config, sessions, roster, data, late, rank_batch=rank_batch)
    last = sessions[-1]
    models, ranked = {}, {}
    current = coverage[last]
    min_universe = 1000 if config["scope"] == "mainboard" else 3000
    full = (
        config["dataset_kind"] == "declared_full"
        and current["expected"] >= min_universe
        and current["coverage"] >= MIN_COVERAGE
        and current["feature_coverage"] >= 0.8
    )
    feature_table = {
        f.symbol: {
            "sector": f.sector,
            "factors": dict(zip(FEATURES, (round(v, 8) for v in f.raw), strict=True)),
            "market_percentiles": dict(zip(FEATURES, (round(v, 6) for v in f.ranks), strict=True)),
        }
        for f in daily[last]
    }
    for target in TARGETS:
        meta, fitted = _training(config, sessions, daily, coverage, data, target)
        models[target] = meta
        result = []
        for f in daily[last]:
            score = _heuristic(f, target)
            probability = None
            method = "cross_sectional_factor_rank"
            if fitted:
                weights, rates = fitted
                raw = _predict(weights, f)
                score = 100 * raw
                method = "heldout_validated_model_rank"
                if full:
                    probability = rates[_bucket(raw)]
            result.append(
                {
                    "symbol": f.symbol,
                    "score": round(score, 6),
                    "historical_calibrated_estimate": round(probability, 6) if probability is not None else None,
                    "method": method,
                }
            )
        ranked[target] = sorted(result, key=lambda x: (-x["score"], x["symbol"]))
    return {
        "schema": REPORT,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "price_sha256": digest(price_raw),
        "session": last,
        "as_of": config["as_of"],
        "scope": config["scope"],
        "dataset_kind": config["dataset_kind"],
        "coverage_status": "declared_full_roster_covered" if full else "sample_or_incomplete_roster",
        "coverage": coverage,
        "sectors": sectors[last],
        "models": models,
        "features": feature_table,
        "rankings": ranked,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Local disclosed panel and roster; missing/late data excluded. Scores are not probabilities. "
        "Calibrated estimates, when available, are historical conditional estimates, not guarantees. "
        "No live orders, intraday auction or independently certified vendor/calendar.",
    }


def configure_parser(p):
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--roster", type=Path, required=True)
    p.add_argument("--bars", type=Path, required=True)
    policy = p.add_mutually_exclusive_group()
    policy.add_argument("--experimental-input-cache", action="store_true", help="bounded scan-local parser cache")
    policy.add_argument(
        "--experimental-input-adaptive", action="store_true", help="online bounded cache admission/bypass"
    )
    policy.add_argument(
        "--experimental-auto",
        action="store_true",
        help="adaptive input; Python rank until native whole-path qualification",
    )
    p.add_argument(
        "--experimental-rank-native", action="store_true", help="explicit installed optional native rank binding"
    )
    p.add_argument(
        "--experimental-rank-min-rows",
        type=int,
        default=256,
        help="keep smaller batches on Python; 0 forces opt-in test",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--verify", type=Path)


def scan_files(
    manifest,
    roster,
    bars,
    *,
    experimental_input_cache=False,
    experimental_input_adaptive=False,
    input_audit=None,
    rank_batch=None,
):
    def unique_pairs(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate manifest key")
            result[k] = v
        return result

    config = json.loads(_read(manifest, 65536), object_pairs_hook=unique_pairs)
    return scan(
        config,
        _read(roster, 160 << 20),
        _read(bars, 160 << 20),
        experimental_input_cache=experimental_input_cache,
        experimental_input_adaptive=experimental_input_adaptive,
        input_audit=input_audit,
        rank_batch=rank_batch,
    )


def run_cli(args):
    import sys

    backend = None
    auto = getattr(args, "experimental_auto", False)
    native = getattr(args, "experimental_rank_native", False)
    adaptive = auto or getattr(args, "experimental_input_adaptive", False)
    if auto and native:
        raise ValueError("auto retains Python rank; choose explicit adaptive/native research instead")
    if native:
        from .experimental_rank_native import InstalledRankBackend

        backend = InstalledRankBackend(_percentiles, min_rows=args.experimental_rank_min_rows)
    audit = {} if adaptive else None
    result = scan_files(
        args.manifest,
        args.roster,
        args.bars,
        experimental_input_cache=getattr(args, "experimental_input_cache", False),
        experimental_input_adaptive=adaptive,
        input_audit=audit,
        rank_batch=backend.rank if backend is not None else None,
    )
    if auto:
        print("EXPERIMENTAL auto rank: Python (native whole-path gate not met)", file=sys.stderr)
    if audit is not None:
        print("EXPERIMENTAL input audit: " + json.dumps(audit, sort_keys=True, separators=(",", ":")), file=sys.stderr)
    if backend is not None:
        print(
            f"EXPERIMENTAL native rank: {backend.native_batches} native batches, "
            f"{backend.native_columns} native columns, {backend.python_batches} Python batches",
            file=sys.stderr,
        )
    payload = encoded(result)
    if args.verify:
        if payload != _read(args.verify, 100 << 20):
            raise ValueError("market scan report mismatch")
        print("VERIFIED")
    else:
        with args.out.open("xb") as file:
            file.write(payload)
        print(f"{result['session']} {result['coverage_status']}: {len(result['rankings']['limit_touch'])} ranked")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    configure_parser(p)
    run_cli(p.parse_args(argv))


if __name__ == "__main__":
    main()
