"""Frozen, paired sector-factor ablation on a declared historical A-share panel."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from .report import digest, encoded

SCHEMA = "evoquant.sector-effect-audit/1"
SECTOR = frozenset({"sector_return", "sector_breadth", "sector_limit_rate", "sector_relative", "stock_relative"})
ARMS = ("full", "no_sector")
REGIMES = ("weak", "mixed", "strong", "unknown")


def _mask(feat):
    # The model centers ranks at 0.5. Masking to 0.5 removes the grouped contribution,
    # including stock-relative-to-sector, but keeps market-wide breadth in both arms.
    return replace(feat, ranks=tuple(0.5 if k in SECTOR else v for k, v in zip(ms.FEATURES, feat.ranks, strict=True)))


def _fit(config, groups):
    if config["dataset_kind"] == "sample":
        return None, "sample_only"
    if any(
        len({d for d, _, _ in group}) < dates or min(sum(y for _, _, y in group), sum(1 - y for _, _, y in group)) < 25
        for group, dates in zip(groups, (18, 8), strict=True)
    ):
        return None, "insufficient_pre_holdout_evidence"
    train, _ = groups
    full, _ = ms._fit([(f, y) for _, f, y in train])
    no_sector, _ = ms._fit([(_mask(f), y) for _, f, y in train])
    return {"full": full, "no_sector": no_sector}, "frozen_training_only"


def _regime(sectors):
    count = sum(x["return_members"] for x in sectors.values())
    breadth = sum(x["return_members"] * x["up_breadth"] for x in sectors.values()) / count if count else None
    if breadth is None:
        return "unknown", None
    breadth = round(breadth, 8)
    return "weak" if breadth <= 0.4 else "strong" if breadth >= 0.6 else "mixed", breadth


def _decision_day(features, day, following, roster, data, fitted, regime, breadth):
    # Freeze all available rankings over the *same* label-blind universe before reading any next-session labels.
    frozen = {}
    masked = [_mask(f) for f in features]
    for target, weights in fitted.items():
        if weights is None:
            continue
        frozen[target] = {
            "full": ra._freeze_ranking(features, target, weights["full"]),
            "no_sector": ra._freeze_ranking(masked, target, weights["no_sector"]),
        }
    rows = {}
    for target, ranks in frozen.items():
        labels = {f.symbol: ra._label_for(f.symbol, day, following, roster, data, target) for f in features}
        known = sum(y is not None for y, _ in labels.values())
        arms = {}
        for name, (ranking, sha) in ranks.items():
            top = ra._labelled_top(ranking, labels)
            arms[name] = {"ranking_sha256": sha, "top5": top, "bounds": ra._bounds(top)}
        a, b = (arms[k]["bounds"] for k in ARMS)
        rows[target] = {
            "decision_date": day,
            "label_date": following,
            "feature_ready": len(features),
            "whole_pool_known": known,
            "market_breadth": breadth,
            "market_regime": regime,
            "arms": arms,
            "paired_lower": round(a["lower"] - b["upper"], 10),
            "paired_upper": round(a["upper"] - b["lower"], 10),
            "top5_overlap": len(
                {x["symbol"] for x in arms["full"]["top5"]} & {x["symbol"] for x in arms["no_sector"]["top5"]}
            ),
        }
    return rows


def _summarize(days):
    if not days:
        return {"decision_dates": 0, "status": "insufficient_evidence", "paired_lower": None, "paired_upper": None}
    count = len(days)
    expected = count * ra.TOP
    coverage = sum(d["whole_pool_known"] for d in days) / max(1, sum(d["feature_ready"] for d in days))
    by_arm = {}
    for arm in ARMS:
        bounds = [day["arms"][arm]["bounds"] for day in days]
        by_arm[arm] = {
            "planned_slots": expected,
            "known": sum(b["known"] for b in bounds),
            "unfilled": sum(b["unfilled"] for b in bounds),
            "lower": round(sum(b["lower"] for b in bounds) / count, 10),
            "upper": round(sum(b["upper"] for b in bounds) / count, 10),
        }
    lower = round(sum(d["paired_lower"] for d in days) / count, 10)
    upper = round(sum(d["paired_upper"] for d in days) / count, 10)
    sufficient = (
        count >= 8
        and coverage >= 0.95
        and all(d["known"] / expected >= 0.95 and d["unfilled"] == 0 for d in by_arm.values())
    )
    status = "insufficient_evidence"
    if sufficient:
        if lower > 0:
            status = "paired_descriptive_advantage_full"
        elif upper < 0:
            status = "paired_descriptive_advantage_no_sector"
        else:
            status = "paired_descriptive_inconclusive"
    return {
        "decision_dates": count,
        "label_coverage": round(coverage, 8),
        "arms": by_arm,
        "paired_lower": lower,
        "paired_upper": upper,
        "status": status,
        "positive_lower_days": sum(d["paired_lower"] > 0 for d in days),
        "negative_upper_days": sum(d["paired_upper"] < 0 for d in days),
        "mean_top5_overlap": round(sum(d["top5_overlap"] for d in days) / count, 6),
    }


def audit(config, roster_raw, price_raw):
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, sectors = ms._market_features(config, sessions, roster, data, late)
    blocks = ra._blocks(sessions)
    following = dict(pairwise(sessions))
    fitted, models = {}, {}
    for target in ms.TARGETS:
        groups, metadata = ra._training_groups(config, blocks, following, daily, coverage, roster, data, target)
        weights, status = _fit(config, groups)
        fitted[target] = weights
        models[target] = {
            "training_status": status,
            "train_calibration": metadata,
            "weights": {
                arm: dict(zip(("intercept", *ms.FEATURES), values, strict=True)) for arm, values in weights.items()
            }
            if weights
            else None,
        }
    results = {target: [] for target in ms.TARGETS}
    skipped = []

    def capture(day, features):
        if not ra._qualified(config, coverage[day]):
            skipped.append(day)
            return
        regime, breadth = _regime(sectors[day])
        rows = _decision_day(features, day, following[day], roster, data, fitted, regime, breadth)
        for target, row in rows.items():
            results[target].append(row)

    if any(weights is not None for weights in fitted.values()):
        ms._market_features(config, sessions, roster, data, late, observer=capture, observe_dates=frozenset(blocks[2]))
    for target, days in results.items():
        models[target]["holdout_days"] = days
        models[target]["paired_holdout"] = _summarize(days)
        models[target]["regimes"] = {
            regime: _summarize([d for d in days if d["market_regime"] == regime]) for regime in REGIMES
        }
    return {
        "schema": SCHEMA,
        "manifest_sha256": digest(encoded(config)),
        "roster_sha256": digest(roster_raw),
        "price_sha256": digest(price_raw),
        "dataset_kind": config["dataset_kind"],
        "scope": config["scope"],
        "as_of": config["as_of"],
        "masked_features": [k for k in ms.FEATURES if k in SECTOR],
        "feature_date_blocks": [list(block) for block in blocks],
        "coverage": coverage,
        "skipped_decision_dates_today_only": skipped,
        "models": models,
        "policy": "fixed two arms, same training dates, same holdout universe, complete top-five freeze before labels",
        "regime_policy": "same-session declared market up-breadth weak<=0.4 strong>=0.6; otherwise mixed",
        "automatic_promotion": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Descriptive paired historical ranking ablation; not causal sector effect, independent evidence, probability, return, or trading signal. No arm is promoted by this audit.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    ms.configure_parser(parser)
    args = parser.parse_args(argv)
    try:
        config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
        report = audit(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
        raw = encoded(report)
        if args.verify:
            if raw != ms._read(args.verify, 100 << 20):
                raise ValueError("sector effect audit report mismatch")
            print("VERIFIED")
        else:
            with Path(args.out).open("xb") as stream:
                stream.write(raw)
            print("AUDITED")
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
