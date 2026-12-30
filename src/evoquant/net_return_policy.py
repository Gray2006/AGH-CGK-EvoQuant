"""Frozen cost-aware return objective and intentional cash, never a live order policy."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from . import ranked_cohort_replay as cr
from .report import digest, encoded

SCHEMA = "evoquant.net-return-policy/1"
EPS = 0.0


def _blocks(sessions):
    dates = sessions[:-2]
    a, b = int(len(dates) * 0.6), int(len(dates) * 0.8)
    return dates[: max(0, a - 2)], dates[a : max(a, b - 2)], dates[b:]


def _predict(weights, feat):
    return weights[0] + sum(w * (v - 0.5) for w, v in zip(weights[1:], feat.ranks, strict=True))


def _fit(samples):
    weights = [sum(y for _, y in samples) / len(samples)] + [0.0] * len(ms.FEATURES)
    for _ in range(120):
        grad = [0.0] * len(weights)
        for f, y in samples:
            err = _predict(weights, f) - y
            grad[0] += err
            for i, v in enumerate(f.ranks, 1):
                grad[i] += err * (v - 0.5)
        for i in range(len(weights)):
            weights[i] -= 0.3 * (grad[i] / len(samples) + (0.02 * weights[i] if i else 0.0))
    return weights


def _training(days, config, daily, coverage, next_two, roster, data):
    samples, labelled_dates = [], set()
    sampled = positives = negatives = 0
    for d in days:
        if not ra._qualified(config, coverage[d]):
            continue
        selected = sorted(daily[d], key=lambda f: hashlib.sha256(f"{d}:{f.symbol}".encode()).digest())[:256]
        sampled += len(selected)
        for f in selected:
            outcome = cr._slot(f.symbol, d, *next_two[d], roster, data, 2)
            if outcome["net_pnl"] is None:
                continue
            y = float(outcome["net_pnl"]) / float(cr.CAPITAL)
            positives += y > 0
            negatives += y < 0
            labelled_dates.add(d)
            samples.append((f, y))
    coverage_rate = len(samples) / sampled if sampled else 0.0
    sufficient = (
        len(labelled_dates) >= 18
        and coverage_rate >= 0.95
        and positives >= 25
        and negatives >= 25
        and config["dataset_kind"] != "sample"
    )
    return (_fit(samples) if sufficient else None), {
        "sampled": sampled,
        "known": len(samples),
        "known_fraction": coverage_rate,
        "positive": positives,
        "negative": negatives,
        "dates": len(labelled_dates),
        "sufficient": sufficient,
    }


def _freeze(features, weights):
    model = (
        sorted(((f.symbol, _predict(weights, f)) for f in features), key=lambda x: (-x[1], x[0]))
        if weights is not None
        else None
    )
    benchmarks = {t: ra._freeze_ranking(features, t) for t in ms.TARGETS}
    chosen = [s for s, p in model if p > EPS][: ra.TOP] if model is not None else []
    return model, chosen, benchmarks


def _policy_cohort(day, entry, exit_, chosen, roster, data, cost):
    result = cr._cohort(day, entry, exit_, chosen, roster, data, cost)
    for row in result["slots"]:
        if row["reason"] == "unfilled_planned_slot":
            row["reason"] = "intentional_cash"
    result["intentional_cash"] = result["unfilled"]
    result["unfilled"] = 0
    return result


def _evaluate_day(features, day, entry, exit_, roster, data, weights):
    # All comparators and model freeze selections before any outcomes are evaluated.
    model, chosen, benchmarks = _freeze(features, weights)
    record = {
        "decision_date": day,
        "feature_ready": len(features),
        "model_rank_sha256": digest(encoded(model)) if model is not None else None,
        "model_top5": [{"symbol": s, "predicted_net_fraction": p} for s, p in (model or [])[: ra.TOP] if p > EPS],
        "benchmark_ranks": {k: v[1] for k, v in benchmarks.items()},
        "variants": {},
    }
    for cost in (1, 2):
        record["variants"][str(cost)] = {
            "model": _policy_cohort(day, entry, exit_, chosen, roster, data, cost) if model is not None else None,
            "benchmarks": {
                k: cr._cohort(day, entry, exit_, [s for s, _ in v[0][: ra.TOP]], roster, data, cost)
                for k, v in benchmarks.items()
            },
        }
    return record


def _summary(records, trained):
    variants = {}
    for cost in ("1", "2"):
        m = [x["variants"][cost]["model"] for x in records] if trained else []
        baselines = {t: [x["variants"][cost]["benchmarks"][t] for x in records] for t in ms.TARGETS}
        sm = cr._summary(m)
        sb = {k: cr._summary(v) for k, v in baselines.items()}
        fill_dates = sum(x["closed_fills"] > 0 for x in m)
        passed = fill_dates >= 8 and all(cr._passes(sm, x) for x in sb.values())
        variants[cost] = {
            "model": sm,
            "benchmarks": sb,
            "cash_comparator_return": 0,
            "model_closed_fill_dates": fill_dates,
            "intentional_cash_slots": sum(x["intentional_cash"] for x in m),
            "pass": passed,
        }
    return {
        "eligible_decision_dates": len(records),
        "variants": variants,
        "pass": all(x["pass"] for x in variants.values()),
    }


def evaluate(config, roster_raw, price_raw):
    if config.get("scope") != "mainboard":
        raise ValueError("cost-aware objective only supports declared ordinary mainboard rules")
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, _ = ms._market_features(config, sessions, roster, data, late)
    blocks = _blocks(sessions)
    next_two = {a: (b, c) for a, b, c in zip(sessions, sessions[1:], sessions[2:])}
    weights, training = _training(blocks[0], config, daily, coverage, next_two, roster, data)
    labels = {d: k for k, days in zip(("calibration", "holdout"), blocks[1:], strict=True) for d in days}
    records = {"calibration": [], "holdout": []}
    skipped = []

    def capture(day, features):
        if not ra._qualified(config, coverage[day]):
            skipped.append(day)
            return
        records[labels[day]].append(_evaluate_day(features, day, *next_two[day], roster, data, weights))

    ms._market_features(config, sessions, roster, data, late, observer=capture, observe_dates=frozenset(labels))
    summaries = {k: _summary(v, weights is not None) for k, v in records.items()}
    passed = (
        config["dataset_kind"] == "declared_full" and weights is not None and all(x["pass"] for x in summaries.values())
    )
    return {
        "schema": SCHEMA,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "price_sha256": digest(price_raw),
        "session": sessions[-1],
        "dataset_kind": config["dataset_kind"],
        "blocks": [list(x) for x in blocks],
        "skipped_decision_dates_today_only": skipped,
        "training": training,
        "weights": dict(zip(("intercept", *ms.FEATURES), weights, strict=True)) if weights is not None else None,
        "summaries": summaries,
        "records": records,
        "policy_gate_pass": passed,
        "model_tokens": 0,
        "model_calls": 0,
        "warning": "Historical cost-aware opening-price proxy; no exact execution, actual orders, portfolio return, or guarantees.",
    }


def configure_parser(parser):
    ms.configure_parser(parser)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    result = evaluate(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
    raw = encoded(result)
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("net return policy report mismatch")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as f:
            f.write(raw)
        print(json.dumps({"status": "EVALUATED", "policy_gate_pass": result["policy_gate_pass"]}))
