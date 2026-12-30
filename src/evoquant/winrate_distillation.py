"""Chronological teacher/student research for net-positive T+1 opening proxies, never orders."""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from . import net_return_policy as nr
from . import ranked_cohort_replay as cr
from .report import digest, encoded

SCHEMA = "evoquant.winrate-distillation/1"
TEACHER_SCHEMA = "evoquant.teacher-score-export/1"
TARGET = "double_cost_t1_net_positive"
ARMS = ("student", "hard_only", "teacher_ensemble", "expected_net", "heuristic")
INTERACTIONS = ((1, 8), (2, 6), (0, 10), (3, 5), (11, 12))
MAX_PER_DAY = 128
TEACHER_LIMIT = 8 << 20


@dataclass(frozen=True)
class Sample:
    day: str
    feat: ms.Feature
    net: float

    @property
    def y(self):
        return int(self.net > 0)

    @property
    def key(self):
        return self.day, self.feat.symbol


def _vector(f, nonlinear=False):
    x = tuple(v - .5 for v in f.ranks)
    return (1., *x, *(4 * x[i] * x[j] for i, j in INTERACTIONS)) if nonlinear else (1., *x)


def _predict(weights, feat, nonlinear=False):
    return ms._sigmoid(sum(w * v for w, v in zip(weights, _vector(feat, nonlinear), strict=True)))


def _logistic(samples, *, nonlinear=False, soft=None):
    rows = [(_vector(s.feat, nonlinear), float(s.y) if soft is None else soft[s.key]) for s in samples]
    if not rows:
        raise ValueError("empty training samples")
    prevalence = min(.999999, max(.000001, sum(y for _, y in rows) / len(rows)))
    weights = [math.log(prevalence / (1 - prevalence))] + [0.] * (len(rows[0][0]) - 1)
    # Fixed training budget/penalty, no holdout parameter search.
    for _ in range(50):
        grad = [0.] * len(weights)
        for x, y in rows:
            error = ms._sigmoid(sum(a * b for a, b in zip(weights, x, strict=True))) - y
            for i, v in enumerate(x):
                grad[i] += error * v
        for i in range(len(weights)):
            weights[i] -= .8 * (grad[i] / len(rows) + (.025 * weights[i] if i else 0.))
    return weights


def _sufficient(samples, dates):
    hits = sum(s.y for s in samples)
    return len({s.day for s in samples}) >= dates and min(hits, len(samples) - hits) >= 25


def _samples(days, config, daily, coverage, next_two, roster, data):
    samples = []
    chosen = 0
    for day in days:
        if not ra._qualified(config, coverage[day]):
            continue
        feats = sorted(daily[day], key=lambda f: hashlib.sha256(f"{day}:{f.symbol}".encode()).digest())[:MAX_PER_DAY]
        chosen += len(feats)
        for f in feats:
            out = cr._slot(f.symbol, day, *next_two[day], roster, data, 2)
            if out["net_pnl"] is not None:
                samples.append(Sample(day, f, float(out["net_pnl"]) / float(cr.CAPITAL)))
    return samples, {
        "sampled": chosen, "known": len(samples), "known_fraction": len(samples) / chosen if chosen else 0.,
        "positive": sum(s.y for s in samples), "dates": len({s.day for s in samples}),
    }


def _oof(days, samples, next_two):
    """Two forward-only folds; purge the two label sessions at each boundary."""
    n = len(days)
    a, b = n // 2, n * 3 // 4
    soft, required, folds = {}, [], []
    for start, end in ((a, b), (b, n)):
        prior = set(days[:max(0, start - 2)])
        later = set(days[start:end])
        train = [s for s in samples if s.day in prior]
        validation = [s for s in samples if s.day in later]
        if not _sufficient(train, 12) or not validation:
            return {}, [], []
        label_through = max(next_two[s.day][1] for s in train)
        if label_through >= days[start]:
            raise ValueError("teacher label crosses a fold boundary")
        linear, nonlinear = _logistic(train), _logistic(train, nonlinear=True)
        for s in validation:
            soft[s.key] = (_predict(linear, s.feat) + _predict(nonlinear, s.feat, True)) / 2
            required.append([s.day, s.feat.symbol, label_through, digest(encoded([s.feat.raw, s.feat.ranks]))])
        folds.append({
            "train_dates": sorted({s.day for s in train}), "score_dates": sorted({s.day for s in validation}),
            "train_label_through": label_through, "training_samples": len(train), "oof_samples": len(validation),
            "linear_weights": linear, "interaction_weights": nonlinear,
        })
    return soft, sorted(required), folds


def _external(raw, required):
    """Strict, declared-provenance import. Not a proof of the third party's chronology."""
    if raw is None:
        return {}, None
    if len(raw) > TEACHER_LIMIT:
        raise ValueError("external teacher export exceeds 8 MiB")
    obj = json.loads(raw, object_pairs_hook=ra._unique)
    ms._fields(obj, ("schema", "target", "source", "authorization", "training_keys_sha256", "rows"))
    if obj["schema"] != TEACHER_SCHEMA or obj["target"] != TARGET:
        raise ValueError("unsupported teacher prediction objective")
    if obj["authorization"] not in ("MIT", "Apache-2.0", "BSD-3-Clause", "owner-authorized-output"):
        raise ValueError("explicit supported license or owner authorization required for teacher outputs")
    if not isinstance(obj["source"], str) or not 1 <= len(obj["source"].strip()) <= 200:
        raise ValueError("teacher source/model revision required")
    if obj["training_keys_sha256"] != digest(encoded(required)) or not required:
        raise ValueError("teacher export is not bound to the exact training folds")
    allowed = {(d, s): through for d, s, through, _ in required}
    scores = {}
    if not isinstance(obj["rows"], list) or len(obj["rows"]) != len(allowed):
        raise ValueError("teacher output must cover exactly the requested training records")
    for row in obj["rows"]:
        ms._fields(row, ("decision_date", "symbol", "score_as_of", "training_label_through", "score"))
        key = ms._day(row["decision_date"]), ms._symbol(row["symbol"])
        through = ms._day(row["training_label_through"])
        score = row["score"]
        if (
            key not in allowed or key in scores or through > allowed[key]
            or through >= key[0] or row["score_as_of"] != key[0] + "T10:00:00Z"
            or type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1
        ):
            raise ValueError("external teacher future, duplicate, invalid or non-training score")
        scores[key] = float(score)
    return scores, {
        "source": obj["source"], "asserted_authorization": obj["authorization"], "rows": len(scores),
        "export_sha256": digest(raw), "provenance": "declared_not_independently_verified",
    }


def _train(config, days, daily, coverage, next_two, roster, data, external_raw):
    samples, stats = _samples(days, config, daily, coverage, next_two, roster, data)
    soft, required, folds = _oof(days, samples, next_two) if config["dataset_kind"] != "sample" else ({}, [], [])
    oof = [s for s in samples if s.key in soft]
    if not (_sufficient(samples, 24) and _sufficient(oof, 8) and stats["known_fraction"] >= .95):
        if external_raw is not None:
            raise ValueError("no eligible chronological training folds for external teacher")
        return None, {"status": "insufficient_training_evidence", **stats, "oof_samples": len(oof)}
    # Teacher sees strictly earlier labels for each distillation record. Final student
    # never uses external scores from the calibration/holdout and can run without a teacher.
    ex, source = _external(external_raw, required)
    mix = {s.key: .5 * s.y + .5 * ((soft[s.key] + ex[s.key]) / 2 if ex else soft[s.key]) for s in oof}
    models = {
        "student": _logistic(oof, soft=mix), "hard_only": _logistic(oof),
        "teacher_linear": _logistic(samples), "teacher_interaction": _logistic(samples, nonlinear=True),
        "expected_net": nr._fit([(s.feat, s.net) for s in samples]),
    }
    return models, {
        "status": "trained_frozen", **stats, "oof_samples": len(oof), "folds": folds,
        "teacher_training_keys": required, "teacher_training_keys_sha256": digest(encoded(required)),
        "training_labels_sha256": digest(encoded([(s.key, s.net) for s in samples])),
        "oof_teacher_scores_sha256": digest(encoded(sorted(soft.items()))),
        "student_targets_sha256": digest(encoded(sorted(mix.items()))),
        "external_teacher": source, "model_weights": models,
    }


def _freeze(features, models):
    scorers = {
        "student": lambda f: _predict(models["student"], f),
        "hard_only": lambda f: _predict(models["hard_only"], f),
        "teacher_ensemble": lambda f: (
            _predict(models["teacher_linear"], f) + _predict(models["teacher_interaction"], f, True)
        ) / 2,
        "expected_net": lambda f: nr._predict(models["expected_net"], f),
        "heuristic": lambda f: ms._heuristic(f, "close_ge5"),
    }
    rankings = {}
    for arm, score in scorers.items():
        rank = sorted(((f.symbol, score(f)) for f in features), key=lambda x: (-x[1], x[0]))
        rankings[arm] = {"sha256": digest(encoded(rank)), "selected": [s for s, _ in rank[:ra.TOP]]}
    return rankings


def _day(features, day, entry, exit_, roster, data, models):
    ranks = _freeze(features, models)
    # Freeze all orders before reading any next-session outcomes.
    return {
        "date": day, "feature_ready": len(features), "ranks": ranks,
        "costs": {str(cost): {
            arm: cr._cohort(day, entry, exit_, ranks[arm]["selected"], roster, data, cost) for arm in ARMS
        } for cost in (1, 2)},
    }


def _metrics(cohorts):
    raw = cr._summary(cohorts)
    planned = ra.TOP * len(cohorts)
    slots = [slot for cohort in cohorts for slot in cohort["slots"]]
    wins = sum(r["status"] == "closed" and float(r["net_pnl"]) > 0 for r in slots)
    closed = sum(r["status"] == "closed" for r in slots)
    unresolved = sum(r["status"] == "unresolved" for r in slots)
    return {
        **raw, "planned_slots": planned, "wins": wins, "closed_net_positive_rate": wins / closed if closed else None,
        "planned_win_lower": wins / planned if planned else None,
        "planned_win_upper": (wins + unresolved) / planned if planned else None,
        "cash_slots": sum(r["status"] == "cash" for r in slots),
    }


def _paired_diagnostics(records, cost, arm, complete, *, comparisons=16):
    # Joint fixed-slot paired effects, not equity portfolio returns. Block samples
    # preserve short-range observed-date dependence; not proof of stationarity.
    win_diff, net_diff = [], []
    for row in records:
        student, comparator = (row["costs"][cost][k] for k in ("student", arm))
        a, b = _metrics([student]), _metrics([comparator])
        win_diff.append((a["planned_win_lower"] - b["planned_win_upper"],
                         a["planned_win_upper"] - b["planned_win_lower"]))
        if student["complete"] and comparator["complete"]:
            net_diff.append(student["net_return"] - comparator["net_return"])
    if not win_diff:
        return {"win_difference_lower": None, "win_difference_upper": None, "block_lower": None}
    lower = sum(a for a, _ in win_diff) / len(win_diff)
    upper = sum(b for _, b in win_diff) / len(win_diff)
    boot_lower = None
    if complete and len(win_diff) >= 20:
        rng = random.Random(20261230)
        n = len(win_diff)
        draws = []
        for _ in range(2048):
            indices = []
            while len(indices) < n:
                start = rng.randrange(n)
                indices.extend((start + j) % n for j in range(3))
            draws.append(sum(win_diff[i][0] for i in indices[:n]) / n)
        # One-sided diagnostic tail with a fixed conservative adjustment for
        # 4 comparisons x 2 costs x 2 validation blocks, not a significance claim.
        boot_lower = sorted(draws)[int(len(draws) * .05 / comparisons)]
    return {"win_difference_lower": round(lower, 10), "win_difference_upper": round(upper, 10),
            "mean_net_difference": round(sum(net_diff) / len(net_diff), 10)
            if len(net_diff) == len(records) else None,
            "block_lower": round(boot_lower, 10) if boot_lower is not None else None}


def _summary(records, expected_days):
    output = {}
    decision_coverage = len(records) / expected_days if expected_days else 0.
    for cost in ("1", "2"):
        metrics = {arm: _metrics([x["costs"][cost][arm] for x in records]) for arm in ARMS}
        student = metrics["student"]
        competitors = [metrics[a] for a in ARMS if a != "student"]
        complete = len(records) >= 8 and decision_coverage >= .95 and all(
            m["complete_cohorts"] == len(records) and not m["unfilled_slots"] and m["closed_fills"] > 0
            for m in metrics.values()
        )
        net = student["mean_all_cohort_net_return"]
        gate = (
            complete and net is not None and net > 0
            and all(net >= m["mean_all_cohort_net_return"] for m in competitors)
            and all(student["planned_win_lower"] > m["planned_win_upper"] for m in competitors)
        )
        paired = {a: _paired_diagnostics(records, cost, a, complete) for a in ARMS if a != "student"}
        robust = gate and all(x["block_lower"] is not None and x["block_lower"] > 0 for x in paired.values())
        output[cost] = {"arms": metrics, "complete_evidence": complete, "descriptive_gate": gate,
                        "paired_diagnostics": paired, "block_diagnostic_gate": robust}
    return {"days": len(records), "expected_days": expected_days, "decision_coverage": decision_coverage,
            "costs": output, "gate": all(x["block_diagnostic_gate"] for x in output.values())}


def evaluate(config, roster_raw, price_raw, external_raw=None):
    if config.get("scope") != "mainboard":
        raise ValueError("distillation supports only declared normal mainboard opening-price proxy")
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, _ = ms._market_features(config, sessions, roster, data, late)
    blocks = nr._blocks(sessions)
    next_two = {a: (b, c) for a, b, c in zip(sessions, sessions[1:], sessions[2:])}
    models, training = _train(config, blocks[0], daily, coverage, next_two, roster, data, external_raw)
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
        "schema": SCHEMA, "target": TARGET, "dataset_kind": config["dataset_kind"], "as_of": config["as_of"],
        "manifest_sha256": digest(encoded(config)), "roster_sha256": digest(roster_raw), "price_sha256": digest(price_raw),
        "feature_date_blocks": [list(x) for x in blocks], "training": training, "records": rows, "summaries": summaries,
        "skipped_decision_dates": skipped, "declared_history_gate": (
            config["dataset_kind"] == "declared_full" and external_raw is None
            and all(x["gate"] for x in summaries.values())
        ),
        "external_provenance_unverified": external_raw is not None,
        "paired_diagnostic_policy": "2048 circular three-observed-date block resamples; fixed one-sided tail .05/16; not significance proof",
        "automatic_promotion": False, "live_eligible": False, "model_calls": 0, "model_tokens": 0,
        "warning": "Fixed top-five T+1 opening proxy, not actual execution, independently certified teacher provenance, statistical significance, portfolio results or guarantees.",
    }


def configure_parser(p):
    ms.configure_parser(p)
    p.add_argument("--teacher", type=Path, help="optional authorized training-only teacher score JSON")


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    raw = encoded(evaluate(
        config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20),
        ms._read(args.teacher, TEACHER_LIMIT) if args.teacher else None,
    ))
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("distillation report verification mismatch")
        print("VERIFIED")
    else:
        with args.out.open("xb") as file:
            file.write(raw)
        print("RESEARCHED")
