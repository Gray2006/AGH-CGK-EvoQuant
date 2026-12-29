"""Fixed multiwindow holdout for the existing decimal linear swap research engine."""

from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from .derivatives import _load, _run, _screen_training, demo
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object, write_report

PLAN = "evoquant.swap-window-plan/1"
SCHEMA = "evoquant.swap-window-report/1"


def study(raw, plan):
    with localcontext() as ctx:
        ctx.prec = 48
        cfg, assets, candidates, train = _load(raw)
        if (
            type(plan) is not dict
            or set(plan) != {"schema", "manifest_sha256", "holdout_ends"}
            or plan["schema"] != PLAN
        ):
            raise ValueError("fixed swap window plan required")
        if plan["manifest_sha256"] != digest(encoded(raw)):
            raise ValueError("swap input differs from fixed plan")
        edges = plan["holdout_ends"]
        if type(edges) is not list or not 2 <= len(edges) <= 8 or any(type(x) is not int for x in edges):
            raise ValueError("declare 2..8 contiguous chronological holdout windows")
        total = len(assets[0].bars)
        warm = max(n for _, n in candidates) + 3
        ranges = []
        prev = train
        for edge in edges:
            if edge - prev < warm or edge > total:
                raise ValueError("every holdout must independently warm up; no overlap or out-of-range data")
            ranges.append((prev, edge))
            prev = edge
        if prev != total:
            raise ValueError("holdouts must cover all post-training data")
        trials, chosen = _screen_training(cfg, assets, candidates, train)
        windows = []
        for start, end in ranges:
            runs = [_run(cfg, assets, chosen, stress, start, end) for stress in (1, 2)]
            good = chosen[0] != "cash" and all(
                D(r["net_return"]) > 0 and r["fills"] > 0 and not r["halted"] for r in runs
            )
            windows.append(
                {"start": start, "end": end, "runs": runs, "positive_cost_stress": good, "cash_comparator_return": "0"}
            )
        prefix = {k: v for k, v in raw.items() if k not in {"assets", "as_of"}}
        prefix["assets"] = [{**a, "bars": a["bars"][:train]} for a in raw["assets"]]
        return {
            "schema": SCHEMA,
            "input_sha256": digest(encoded(raw)),
            "plan_sha256": digest(encoded(plan)),
            "source": raw["source"],
            "vintage": raw["vintage"],
            "train_bars": train,
            "training_scope_sha256": digest(encoded(prefix)),
            "training_evidence_sha256": digest(encoded(trials)),
            "selection": {"factor": chosen[0], "lookback": chosen[1]},
            "training": trials,
            "windows": windows,
            "all_windows_positive_cost_stress": all(w["positive_cost_stress"] for w in windows),
            "limitations": [
                "fixed_local_plan_not_external_preregistration",
                "not_statistically_independent",
                "observed_bar_marks_not_exchange_execution",
                "no_strategy_reselection_no_training_or_model_calls_on_holdout",
                "no_persistent_model_learning_no_live_orders",
            ],
        }


def write_demo(folder: Path):
    folder.mkdir(parents=True, exist_ok=False)
    raw = demo(folder / "manifest.json")
    plan = {"schema": PLAN, "manifest_sha256": digest(encoded(raw)), "holdout_ends": [90, 120]}
    (folder / "plan.json").write_bytes(encoded(plan))
    return {"folder": str(folder), "synthetic": True}


def run(manifest: Path, plan: Path, out: Path, *, verify=False):
    report = study(read_object(manifest, 8 * 1024 * 1024), read_object(plan))
    if verify:
        if (
            out.is_symlink()
            or not out.is_file()
            or out.stat().st_size > REPORT_LIMIT
            or out.read_bytes() != encoded(report)
        ):
            raise ValueError("multiwindow report or inputs changed")
        return {"verified": True, "report_sha256": digest(encoded(report))}
    write_report(out, report)
    return {
        "status": "FIXED_MULTIWINDOW_RESEARCH",
        "report": str(out),
        "all_windows_positive_cost_stress": report["all_windows_positive_cost_stress"],
    }
