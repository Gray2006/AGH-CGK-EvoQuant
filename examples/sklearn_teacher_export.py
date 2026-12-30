"""Optional local third-party tree teacher; export only pre-holdout cross-fitted scores.

Requires scikit-learn in the user's separate research environment, not desktop runtime.
The input panel and permitted uses remain the user's responsibility.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evoquant import market_rank_audit as ra
from evoquant import market_scan as ms
from evoquant import net_return_policy as nr
from evoquant import winrate_distillation as wd
from evoquant.report import digest, encoded


def export(config, roster_raw, price_raw):
    import sklearn
    from sklearn.ensemble import HistGradientBoostingClassifier
    from threadpoolctl import threadpool_limits

    if config.get("scope") != "mainboard" or config.get("dataset_kind") == "sample":
        raise ValueError("teacher needs permitted mainboard training history")
    sessions, roster, data, late = ms._load(config, roster_raw, price_raw)
    daily, coverage, _ = ms._market_features(config, sessions, roster, data, late)
    days = nr._blocks(sessions)[0]
    next_two = {a: (b, c) for a, b, c in zip(sessions, sessions[1:], sessions[2:])}
    samples, stats = wd._samples(days, config, daily, coverage, next_two, roster, data)
    _, required, folds = wd._oof(days, samples, next_two)
    if not folds or stats["known_fraction"] < .95:
        raise ValueError("insufficient teacher folds")
    rows = []
    with threadpool_limits(limits=1):
        for fold in folds:
            train_dates, score_dates = set(fold["train_dates"]), set(fold["score_dates"])
            train = [s for s in samples if s.day in train_dates]
            score = [s for s in samples if s.day in score_dates]
            # Frozen low-complexity gradient boosting teacher. No parameter tuning.
            model = HistGradientBoostingClassifier(
                max_iter=40, max_leaf_nodes=7, max_depth=3, l2_regularization=1.0,
                early_stopping=False, random_state=0,
            )
            model.fit([s.feat.ranks for s in train], [s.y for s in train])
            predictions = model.predict_proba([s.feat.ranks for s in score])
            for s, prob in zip(score, predictions[:, list(model.classes_).index(1)], strict=True):
                rows.append({
                    "decision_date": s.day, "symbol": s.feat.symbol, "score_as_of": s.day+"T10:00:00Z",
                    "training_label_through": fold["train_label_through"], "score": float(prob),
                })
    result = {
        "schema": wd.TEACHER_SCHEMA, "target": wd.TARGET,
        "source": f"local scikit-learn {sklearn.__version__} HistGradientBoostingClassifier fixed-v1",
        "authorization": "owner-authorized-output",
        "training_keys_sha256": digest(encoded(required)), "rows": rows,
    }
    # Reuse the production input contract. No holdout predictions are exported.
    wd._external(encoded(result), required)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "roster", "bars", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    cfg = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    result = export(cfg, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
    with args.out.open("xb") as file:
        file.write(encoded(result))


if __name__ == "__main__":
    main()
