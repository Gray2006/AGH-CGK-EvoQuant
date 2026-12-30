"""Separate causal full-universe ranking/coverage audit; legacy /1 stays unchanged."""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path

from . import market_scan as ms
from .report import digest, encoded

REPORT = "evoquant.market-ranking-audit/1"
QUANTILES = (0.25, 0.50, 0.75, 0.90, 0.95, 0.99)
TOP = 5


def _blocks(sessions):
    historical = sessions[:-1]
    a, b = int(len(historical) * 0.6), int(len(historical) * 0.8)
    return historical[: max(0, a - 1)], historical[a : max(a, b - 1)], historical[b:]


def _qualified(config, coverage):
    min_count = 1000 if config["scope"] == "mainboard" else 3000
    return (
        coverage["coverage"] >= ms.MIN_COVERAGE
        and coverage["feature_coverage"] >= 0.8
        and (config["dataset_kind"] != "declared_full" or coverage["expected"] >= min_count)
    )


def _label_for(symbol, day, next_day, roster, data, target):
    status = roster[next_day].get(symbol)
    if status is None:
        return None, "next_roster_missing"
    if status[1] != "normal":
        return None, "next_" + status[1]
    if symbol not in data[next_day]:
        return None, "next_quote_unavailable"
    pair = ms._labels(symbol, data[day], data[next_day])
    if pair is None:
        return None, "price_pair_unavailable"
    if pair[target] is None:
        return None, "next_limit_unavailable"
    return pair[target], "known"


def _training_groups(config, blocks, next_day, daily, coverage, roster, data, target):
    groups, metadata = [], []
    for block in blocks[:2]:
        labelled = []
        declared = sampled = eligible_dates = 0
        for day in block:
            if not _qualified(config, coverage[day]):
                continue
            eligible_dates += 1
            declared += coverage[day]["feature_ready"]
            selected = sorted(daily[day], key=lambda f: hashlib.sha256(f"{day}:{f.symbol}".encode()).digest())[:256]
            sampled += len(selected)
            # The sample is fixed using only current-day features and a deterministic ID hash.
            for feat in selected:
                y, _ = _label_for(feat.symbol, day, next_day[day], roster, data, target)
                if y is not None:
                    labelled.append((day, feat, y))
        groups.append(labelled)
        metadata.append(
            {
                "eligible_decision_dates": eligible_dates,
                "full_feature_ready_count": declared,
                "label_blind_sampled": sampled,
                "known_labels": len(labelled),
                "positive_labels": sum(y for _, _, y in labelled),
                "labelled_dates": len({d for d, _, _ in labelled}),
            }
        )
    return groups, metadata


def _edges(weights, train):
    scores = sorted(ms._predict(weights, feat) for _, feat, _ in train)
    return sorted({scores[min(len(scores) - 1, max(0, math.ceil(len(scores) * q) - 1))] for q in QUANTILES})


def _bucket(edges, score):
    return bisect.bisect_right(edges, score)


def _calibration(weights, edges, samples):
    counts = [0] * (len(edges) + 1)
    hits = [0] * len(counts)
    dates = [set() for _ in counts]
    for day, feat, y in samples:
        k = _bucket(edges, ms._predict(weights, feat))
        counts[k] += 1
        hits[k] += y
        dates[k].add(day)
    nd = [len(days) for days in dates]
    rates = [(h + 1) / (n + 2) if n >= 20 and d >= 5 else None for h, n, d in zip(hits, counts, nd, strict=True)]
    return rates, counts, nd


def _model(config, blocks, next_day, daily, coverage, roster, data, target):
    groups, meta = _training_groups(config, blocks, next_day, daily, coverage, roster, data, target)
    info = {
        "target": target,
        "train_calibration": meta,
        "status": "insufficient_model_evidence",
        "rank_gate_pass": False,
        "probability_gate_pass": False,
    }
    if config["dataset_kind"] == "sample":
        info["status"] = "sample_only_no_calibration"
        return info, None
    if any(
        len({d for d, _, _ in g}) < need or min(sum(y for _, _, y in g), sum(1 - y for _, _, y in g)) < 25
        for g, need in zip(groups, (18, 8), strict=True)
    ):
        return info, None
    train, cal = groups
    weights, base = ms._fit([(f, y) for _, f, y in train])
    edges = _edges(weights, train)
    rates, counts, dates = _calibration(weights, edges, cal)
    info.update(
        weights=dict(zip(("intercept", *ms.FEATURES), weights, strict=True)),
        train_base_rate=base,
        training_score_edges=edges,
        calibration_rates=rates,
        calibration_counts=counts,
        calibration_date_counts=dates,
        status="model_pending_full_rank_holdout",
    )
    return info, (weights, base, edges, rates)


def _freeze_ranking(features, target, weights=None):
    """Freeze every eligible current candidate and all top-five IDs before labels."""
    scores = [
        (f.symbol, ms._predict(weights, f) if weights is not None else ms._heuristic(f, target)) for f in features
    ]
    scores.sort(key=lambda x: (-x[1], x[0]))
    # The canonical digest includes both ordered symbols and exact model scores.
    return scores, digest(encoded(scores))


def _labelled_top(ranking, labels):
    rows = []
    for symbol, score in ranking[:TOP]:
        y, reason = labels[symbol]
        rows.append({"symbol": symbol, "score": round(score, 10), "label": y, "label_status": reason})
    return rows


def _bounds(rows):
    known = sum(r["label"] is not None for r in rows)
    hits = sum(r["label"] == 1 for r in rows)
    unresolved = len(rows) - known
    return {
        "selected": len(rows),
        "planned": TOP,
        "unfilled": TOP - len(rows),
        "known": known,
        "hits": hits,
        "unresolved": unresolved,
        "lower": hits / TOP,
        "upper": (hits + unresolved) / TOP,
    }


def _decision_day(features, day, following, roster, data, fitted):
    # Absolutely no label lookup in the ranking phase, including probability support.
    frozen = {}
    for target in ms.TARGETS:
        model = fitted[target]
        hr, hh = _freeze_ranking(features, target)
        mr, mh = _freeze_ranking(features, target, model[0]) if model else (None, None)
        frozen[target] = (hr, hh, mr, mh)
    results = {}
    for target in ms.TARGETS:
        hr, hh, mr, mh = frozen[target]
        labels = {f.symbol: _label_for(f.symbol, day, following, roster, data, target) for f in features}
        known = sum(y is not None for y, _ in labels.values())
        hits = sum(y == 1 for y, _ in labels.values())
        n = len(features)
        heuristic_top = _labelled_top(hr, labels)
        model_top = _labelled_top(mr, labels) if mr is not None else []
        # Probability is audited separately over all known eligible rows; it cannot prune ranking.
        prob = {"scored_known": 0, "supported": 0, "squared_error": 0.0, "baseline_error": 0.0, "buckets": []}
        if mr is not None:
            _, base, edges, rates = fitted[target]
            bins = defaultdict(lambda: [0, 0.0, 0])
            for symbol, raw in mr:
                k = _bucket(edges, raw)
                p = rates[k]
                y, _ = labels[symbol]
                if p is None:
                    continue
                prob["supported"] += 1
                if y is None:
                    continue
                prob["scored_known"] += 1
                prob["squared_error"] += (p - y) ** 2
                prob["baseline_error"] += (base - y) ** 2
                bins[k][0] += 1
                bins[k][1] += p
                bins[k][2] += y
            prob["buckets"] = [[k, *values] for k, values in sorted(bins.items())]
        results[target] = {
            "decision_date": day,
            "label_date": following,
            "feature_ready": n,
            "whole_pool_known": known,
            "whole_pool_hits": hits,
            "whole_pool_lower": hits / n if n else 0.0,
            "whole_pool_upper": (hits + n - known) / n if n else 0.0,
            "unresolved_reasons": dict(
                sorted(Counter(reason for _, reason in labels.values() if reason != "known").items())
            ),
            "heuristic_ranking_sha256": hh,
            "model_ranking_sha256": mh,
            "heuristic_top5": heuristic_top,
            "model_top5": model_top,
            "heuristic_bounds": _bounds(heuristic_top),
            "model_bounds": _bounds(model_top) if mr is not None else None,
            "probability_audit": prob,
        }
    return results


def _aggregate(days, has_model):
    eligible = sum(d["feature_ready"] for d in days)
    known = sum(d["whole_pool_known"] for d in days)
    count = len(days)
    if not count:
        return {"decision_dates": 0, "model_rank_pass": False, "probability_pass": False}
    hm = [d["heuristic_bounds"] for d in days]
    model = [d["model_bounds"] for d in days] if has_model else []
    pool_lower = sum(d["whole_pool_lower"] for d in days) / count
    pool_upper = sum(d["whole_pool_upper"] for d in days) / count
    h_lower = sum(x["lower"] for x in hm) / count
    h_upper = sum(x["upper"] for x in hm) / count
    m_lower = sum(x["lower"] for x in model) / count if model else None
    m_upper = sum(x["upper"] for x in model) / count if model else None
    h_resolution = sum(x["known"] for x in hm) / (TOP * count)
    m_resolution = sum(x["known"] for x in model) / (TOP * count) if model else 0.0
    pool_resolution = known / eligible if eligible else 0.0
    rank_pass = bool(
        model
        and count >= 8
        and min(h_resolution, m_resolution, pool_resolution) >= 0.95
        and all(x["unfilled"] == 0 for x in hm + model)
        and m_lower > pool_upper
        and m_lower + 1e-12 >= h_upper
    )
    probs = [d["probability_audit"] for d in days]
    scored = sum(x["scored_known"] for x in probs)
    supported = sum(x["supported"] for x in probs)
    sq = sum(x["squared_error"] for x in probs)
    base = sum(x["baseline_error"] for x in probs)
    scored_days = sum(x["scored_known"] > 0 for x in probs)
    wins = sum(x["scored_known"] > 0 and x["squared_error"] < x["baseline_error"] for x in probs)
    bucket_sums = defaultdict(lambda: [0, 0.0, 0])
    for x in probs:
        for k, n, p, y in x["buckets"]:
            bucket_sums[k][0] += n
            bucket_sums[k][1] += p
            bucket_sums[k][2] += y
    ece = sum(abs(p - y) for _, p, y in bucket_sums.values()) / scored if scored else None
    probability_coverage = scored / eligible if eligible else 0.0
    probability_pass = bool(
        scored
        and probability_coverage >= 0.95
        and pool_resolution >= 0.95
        and sq < base
        and ece <= 0.10
        and scored_days >= 8
        and wins >= math.ceil(0.5 * scored_days)
    )
    return {
        "decision_dates": count,
        "eligible_panel_rows": eligible,
        "known_panel_labels": known,
        "whole_pool_label_coverage": round(pool_resolution, 8),
        "mean_daily_pool_lower": round(pool_lower, 8),
        "mean_daily_pool_upper": round(pool_upper, 8),
        "heuristic_planned": TOP * count,
        "heuristic_known": sum(x["known"] for x in hm),
        "heuristic_hits": sum(x["hits"] for x in hm),
        "heuristic_unfilled": sum(x["unfilled"] for x in hm),
        "heuristic_lower": round(h_lower, 8),
        "heuristic_upper": round(h_upper, 8),
        "model_planned": TOP * count if has_model else 0,
        "model_known": sum(x["known"] for x in model),
        "model_hits": sum(x["hits"] for x in model),
        "model_unfilled": sum(x["unfilled"] for x in model),
        "model_lower": round(m_lower, 8) if model else None,
        "model_upper": round(m_upper, 8) if model else None,
        "model_rank_pass": rank_pass,
        "probability_evidence": {
            "supported": supported,
            "scored_known": scored,
            "coverage": round(probability_coverage, 8),
            "brier": round(sq / scored, 10) if scored else None,
            "baseline_brier": round(base / scored, 10) if scored else None,
            "ece": round(ece, 10) if ece is not None else None,
            "days_scored": scored_days,
            "days_beating_baseline": wins,
        },
        "probability_pass": probability_pass,
    }


def audit(config, roster_raw, price_raw):
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, _ = ms._market_features(config, sessions, roster, data, late)
    blocks = _blocks(sessions)
    next_day = dict(pairwise(sessions))
    meta = {}
    fitted = {}
    for target in ms.TARGETS:
        meta[target], fitted[target] = _model(config, blocks, next_day, daily, coverage, roster, data, target)
    heldout = {target: [] for target in ms.TARGETS}
    skipped = []

    def capture(day, features):
        if not _qualified(config, coverage[day]):
            skipped.append(day)
            return
        result = _decision_day(features, day, next_day[day], roster, data, fitted)
        for target in ms.TARGETS:
            heldout[target].append(result[target])

    # Recompute per-day cross-section. The observer retains only top-five rows and aggregate receipts.
    ms._market_features(config, sessions, roster, data, late, observer=capture, observe_dates=frozenset(blocks[2]))
    last = sessions[-1]
    current_full = config["dataset_kind"] == "declared_full" and _qualified(config, coverage[last])
    ranked = {}
    for target in ms.TARGETS:
        summary = _aggregate(heldout[target], fitted[target] is not None)
        meta[target].update(
            holdout=summary,
            holdout_days=heldout[target],
            rank_gate_pass=summary["model_rank_pass"],
            probability_gate_pass=summary["probability_pass"],
        )
        # Synthetic/declared incomplete results never become operationally calibrated suggestions.
        eligible_model = current_full and summary["model_rank_pass"] and fitted[target] is not None
        rank, sha = _freeze_ranking(daily[last], target, fitted[target][0] if eligible_model else None)
        latest = []
        for symbol, score in rank:
            rate = None
            if eligible_model and summary["probability_pass"]:
                _, _, edges, rates = fitted[target]
                rate = rates[_bucket(edges, score)]
            latest.append(
                {
                    "symbol": symbol,
                    "score": round(score * 100 if eligible_model else score, 8),
                    "historical_calibrated_estimate": round(rate, 8) if rate is not None else None,
                    "method": "full_rank_holdout_model" if eligible_model else "fixed_factor_rank",
                }
            )
        ranked[target] = {"ranking_sha256": sha, "model_selected": bool(eligible_model), "candidates": latest}
        if fitted[target] is not None:
            meta[target]["status"] = "rank_gate_pass" if summary["model_rank_pass"] else "rank_gate_failed"
    return {
        "schema": REPORT,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "price_sha256": digest(price_raw),
        "session": last,
        "as_of": config["as_of"],
        "scope": config["scope"],
        "dataset_kind": config["dataset_kind"],
        "current_full_declared_coverage": current_full,
        "coverage": coverage,
        "feature_date_blocks": [list(b) for b in blocks],
        "skipped_decision_dates_today_only": skipped,
        "ranking_policy": "all current feature-ready names sorted before future labels; planned top5, never replace unresolved",
        "calibration_policy": "training score quantiles; independent probability support gate",
        "models": meta,
        "rankings": ranked,
        "model_tokens": 0,
        "model_calls": 0,
        "warning": "Historical declared panel audit only; unresolved outcomes retained. No trading, live quote guarantee or certified exchange roster.",
    }


def configure_parser(p):
    ms.configure_parser(p)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=_unique)
    result = audit(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
    raw = encoded(result)
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("full ranking audit report mismatch")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as f:
            f.write(raw)
        print(
            json.dumps(
                {
                    "status": "AUDITED",
                    "session": result["session"],
                    "rank_gates": {k: v["rank_gate_pass"] for k, v in result["models"].items()},
                },
                ensure_ascii=False,
            )
        )


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate manifest key")
        result[k] = v
    return result
