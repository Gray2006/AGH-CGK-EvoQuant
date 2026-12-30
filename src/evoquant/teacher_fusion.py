"""Chronological multi-teacher fusion, with reliability and redundancy estimated training-only."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from . import net_return_policy as nr
from . import ranked_cohort_replay as cr
from . import winrate_distillation as wd
from .report import digest, encoded

SCHEMA = "evoquant.multi-teacher-fusion/1"
BUNDLE = "evoquant.teacher-bundle/1"
BUNDLE_LIMIT = 24 << 20
ARMS = ("student", "equal_student", "hard_only", "teacher_ensemble", "expected_net", "heuristic")


def _bundle(raw, required):
    if raw is None:
        return {}, []
    if len(raw) > BUNDLE_LIMIT:
        raise ValueError("teacher bundle exceeds 24 MiB")
    obj = json.loads(raw, object_pairs_hook=ra._unique)
    ms._fields(obj, ("schema", "teachers"))
    if obj["schema"] != BUNDLE or not isinstance(obj["teachers"], list) or not 2 <= len(obj["teachers"]) <= 4:
        raise ValueError("bundle requires two to four authorized teachers")
    scores, metadata, sources, vectors = {}, [], set(), set()
    for i, teacher in enumerate(obj["teachers"], 1):
        packed = encoded(teacher)
        values, source = wd._external(packed, required)
        name = source["source"].strip().casefold()
        vector = digest(encoded(sorted(values.items())))
        if name in sources or vector in vectors:
            raise ValueError("duplicate teacher source or identical predictions in one bundle")
        ident = f"external_{i}"
        sources.add(name)
        vectors.add(vector)
        scores[ident] = values
        metadata.append({"id": ident, **source, "prediction_vector_sha256": vector})
    return scores, metadata


def _correlation(a, b):
    mu, mv = sum(a) / len(a), sum(b) / len(b)
    m = [x - mu for x in a]
    n = [x - mv for x in b]
    denom = math.sqrt(sum(x * x for x in m) * sum(y * y for y in n))
    return sum(x * y for x, y in zip(m, n, strict=True)) / denom if denom > 1e-14 else (1. if a == b else 0.)


def _weights(scores, samples):
    names = list(scores)
    by_day = defaultdict(list)
    for s in samples:
        by_day[s.day].append(s)
    if len(by_day) < 5:
        return {k: 1 / len(names) for k in names}, [[k] for k in names], None
    brier = {
        k: sum(sum((scores[k][s.key] - s.y) ** 2 for s in group) / len(group)
               for group in by_day.values()) / len(by_day)
        for k in names
    }
    # Connected highly correlated teacher groups receive one vote per group rather
    # than duplicating an economically similar teacher. Computed on prior records.
    groups = [[x] for x in names]
    for i, a in enumerate(names):
        for b in names[i+1:]:
            av = [scores[a][s.key] for s in samples]
            bv = [scores[b][s.key] for s in samples]
            if _correlation(av, bv) >= .98:
                ga = next(g for g in groups if a in g)
                gb = next(g for g in groups if b in g)
                if ga is not gb:
                    ga.extend(gb)
                    groups.remove(gb)
    strengths = [1 / (.05 + sum(brier[k] for k in g) / len(g)) for g in groups]
    weights = {}
    for g, strength in zip(groups, strengths, strict=True):
        mass = .5 / len(groups) + .5 * strength / sum(strengths)
        for k in g:
            weights[k] = mass / len(g)
    return weights, groups, brier


def _fit(config, train_days, daily, coverage, next_two, roster, data, bundle_raw):
    samples, stats = wd._samples(train_days, config, daily, coverage, next_two, roster, data)
    soft, required, folds = wd._oof(train_days, samples, next_two) if config["dataset_kind"] != "sample" else ({}, [], [])
    oof = [s for s in samples if s.key in soft]
    if not (wd._sufficient(samples, 24) and wd._sufficient(oof, 8) and stats["known_fraction"] >= .95):
        if bundle_raw is not None:
            raise ValueError("no eligible chronological training folds for teacher bundle")
        return None, {"status": "insufficient_training_evidence", **stats, "oof_samples": len(oof)}
    external, metadata = _bundle(bundle_raw, required)
    scores = {"internal_linear": {}, "internal_interaction": {}, **external}
    for fold in folds:
        days = set(fold["score_dates"])
        for s in oof:
            if s.day in days:
                scores["internal_linear"][s.key] = wd._predict(fold["linear_weights"], s.feat)
                scores["internal_interaction"][s.key] = wd._predict(fold["interaction_weights"], s.feat, True)
    adaptive, equal, records = {}, {}, []
    first = set(folds[0]["score_dates"])
    for index, fold in enumerate(folds):
        days = set(fold["score_dates"])
        # Purge the two-session outcome horizon at the META fold boundary too.
        prior = [] if index == 0 else [
            s for s in oof if s.day in first and next_two[s.day][1] < min(days)
        ]
        weights, groups, errors = _weights(scores, prior)
        for s in oof:
            if s.day in days:
                teacher_mix = sum(weights[k] * values[s.key] for k, values in scores.items())
                teacher_equal = sum(values[s.key] for values in scores.values()) / len(scores)
                adaptive[s.key] = .5 * s.y + .5 * teacher_mix
                equal[s.key] = .5 * s.y + .5 * teacher_equal
        records.append({
            **fold, "meta_label_through": max((next_two[s.day][1] for s in prior), default=None),
            "meta_records": len(prior), "meta_dates": sorted({s.day for s in prior}),
            "teacher_weights": weights, "correlation_groups": groups, "prior_brier": errors,
        })
    models = {
        "student": wd._logistic(oof, soft=adaptive), "equal_student": wd._logistic(oof, soft=equal),
        "hard_only": wd._logistic(oof), "teacher_linear": wd._logistic(samples),
        "teacher_interaction": wd._logistic(samples, nonlinear=True),
        "expected_net": nr._fit([(s.feat, s.net) for s in samples]),
    }
    return models, {
        "status": "trained_frozen", **stats, "oof_samples": len(oof), "teachers": list(scores),
        "external_teachers": metadata, "teacher_bundle_sha256": digest(bundle_raw) if bundle_raw else None,
        "teacher_training_keys": required, "teacher_training_keys_sha256": digest(encoded(required)), "folds": records,
        "adaptive_targets_sha256": digest(encoded(sorted(adaptive.items()))),
        "equal_targets_sha256": digest(encoded(sorted(equal.items()))),
        "model_weights": models,
    }


def _day(features, day, entry, exit_, roster, data, models):
    ranks = wd._freeze(features, models)
    equal = sorted(((f.symbol, wd._predict(models["equal_student"], f)) for f in features), key=lambda x: (-x[1], x[0]))
    ranks["equal_student"] = {"sha256": digest(encoded(equal)), "selected": [s for s, _ in equal[:ra.TOP]]}
    return {
        "date": day, "feature_ready": len(features), "ranks": ranks,
        "costs": {str(cost): {
            arm: cr._cohort(day, entry, exit_, ranks[arm]["selected"], roster, data, cost) for arm in ARMS
        } for cost in (1, 2)},
    }


def _summary(records, expected_days):
    costs = {}
    fraction = len(records) / expected_days if expected_days else 0.
    for cost in ("1", "2"):
        metrics = {arm: wd._metrics([x["costs"][cost][arm] for x in records]) for arm in ARMS}
        student = metrics["student"]
        competitors = [metrics[a] for a in ARMS if a != "student"]
        complete = len(records) >= 8 and fraction >= .95 and all(
            m["complete_cohorts"] == len(records) and not m["unfilled_slots"] and m["closed_fills"] > 0
            for m in metrics.values()
        )
        net = student["mean_all_cohort_net_return"]
        gate = (
            complete and net is not None and net > 0
            and all(net >= m["mean_all_cohort_net_return"] for m in competitors)
            and all(student["planned_win_lower"] > m["planned_win_upper"] for m in competitors)
        )
        paired = {a: wd._paired_diagnostics(records, cost, a, complete, comparisons=20)
                  for a in ARMS if a != "student"}
        robust = gate and all(x["block_lower"] is not None and x["block_lower"] > 0 for x in paired.values())
        costs[cost] = {"arms": metrics, "complete_evidence": complete, "descriptive_gate": gate,
                       "paired_diagnostics": paired, "block_diagnostic_gate": robust}
    return {"days": len(records), "expected_days": expected_days, "decision_coverage": fraction,
            "costs": costs, "gate": all(x["block_diagnostic_gate"] for x in costs.values())}


def evaluate(config, roster_raw, price_raw, bundle_raw=None):
    if config.get("scope") != "mainboard":
        raise ValueError("multi-teacher fusion uses declared mainboard opening-price proxy only")
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, _ = ms._market_features(config, sessions, roster, data, late)
    blocks = nr._blocks(sessions)
    next_two = {a: (b, c) for a, b, c in zip(sessions, sessions[1:], sessions[2:])}
    models, training = _fit(config, blocks[0], daily, coverage, next_two, roster, data, bundle_raw)
    labels = {d: name for name, days in zip(("calibration", "holdout"), blocks[1:], strict=True) for d in days}
    rows = {"calibration": [], "holdout": []}
    skipped = []

    def observe(day, features):
        if not ra._qualified(config, coverage[day]):
            skipped.append(day)
            return
        rows[labels[day]].append(_day(features, day, *next_two[day], roster, data, models))

    if models:
        ms._market_features(config, sessions, roster, data, late, observer=observe, observe_dates=frozenset(labels))
    summaries = {key: _summary(rows[key], len(block))
                 for key, block in zip(("calibration", "holdout"), blocks[1:], strict=True)}
    return {
        "schema": SCHEMA, "target": wd.TARGET, "dataset_kind": config["dataset_kind"], "as_of": config["as_of"],
        "manifest_sha256": digest(encoded(config)), "roster_sha256": digest(roster_raw), "price_sha256": digest(price_raw),
        "feature_date_blocks": [list(x) for x in blocks], "training": training, "records": rows, "summaries": summaries,
        "skipped_decision_dates": skipped, "declared_history_gate": (
            config["dataset_kind"] == "declared_full" and bundle_raw is None and all(x["gate"] for x in summaries.values())
        ),
        "external_provenance_unverified": bundle_raw is not None,
        "paired_diagnostic_policy": "2048 circular 3-observed-day blocks; one-sided tail .05/20; not significance proof",
        "automatic_promotion": False, "live_eligible": False, "model_calls": 0, "model_tokens": 0,
        "warning": "Research only, fixed T+1 opening proxy, no broker orders; external prediction provenance is declared.",
    }


def configure_parser(p):
    ms.configure_parser(p)
    p.add_argument("--teacher-bundle", type=Path)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    raw = encoded(evaluate(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20),
                           ms._read(args.teacher_bundle, BUNDLE_LIMIT) if args.teacher_bundle else None))
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("multi-teacher fusion report mismatch")
        print("VERIFIED")
    else:
        with args.out.open("xb") as file:
            file.write(raw)
        print("RESEARCHED")
