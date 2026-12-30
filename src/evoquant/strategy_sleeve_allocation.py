"""Training-only diversified strategy sleeves with explicit unallocated cash.

New additive research contract, not execution instructions or a portfolio
recommendation. An allocation can be built with no evaluation data available.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from decimal import ROUND_FLOOR, localcontext
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from . import ENGINE_CONTRACT_VERSION
from .data import parse
from .engine import Config, run
from .external_evidence_audit import _window_hashes
from .factor_mining import enumerate_candidates, verify_mining
from .independent_validation import _contained, _verified_bytes
from .portfolio import MODES, _ratio, portfolio_report
from .portfolio import SCHEMA as PORTFOLIO_SCHEMA
from .portfolio_compose import CASH_SPEC, MAX_INPUT_BYTES, MAX_REPLAY_WORK, _plan
from .portfolio_integrity import EconomicPaths
from .report import digest, encoded
from .strategy_dsl import ExpressionStrategy
from .strategy_research import REPORT_LIMIT, _gate, read_object, write_report
from .walkforward import stress_config

POLICY_SCHEMA = "evoquant.sleeve-allocation-policy/1"
SCHEMA = "evoquant.strategy-sleeve-allocation/1"
EVALUATION_SCHEMA = "evoquant.strategy-sleeve-evaluation/1"
MIN_COMMON = 22
MAX_POOL = 8
MAX_TRAIN_SESSIONS = 2000
MAX_ADDITIONAL_WORK = 256000
POLICY_FIELDS = {
    "schema",
    "plan_sha256",
    "global_cash_reserve",
    "asset_cash_vote",
    "max_slot_vote",
    "max_active_slots",
    "pool_limit",
    "max_signal_overlap",
    "max_positive_return_correlation",
}


def _decimal(value):
    return format(value, "f")


def _bound_path(value, expected_hash):
    if type(value) is not str or type(expected_hash) is not str or not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
        raise ValueError("relative file and exact SHA-256 required")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts or "\\" in value or ":" in value:
        raise ValueError("allocation inputs must be local relative paths")
    return path


def _read_bound(root, name, sha, limit):
    _bound_path(name, sha)
    path = _contained(root, name, sha, limit)
    return _verified_bytes(path, sha, limit)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate mining JSON key")
        result[key] = value
    return result


def _read_mining(root, entry):
    raw = _read_bound(root, entry["mining_report"], entry["mining_report_sha256"], REPORT_LIMIT)
    obj = json.loads(raw, object_pairs_hook=_unique)
    if type(obj) is not dict:
        raise ValueError("expected mining object")
    return obj, len(raw)


def default_policy(plan_path: Path):
    plan = _plan(plan_path)
    cfg = Config(**plan["config"]).values()
    return {
        "schema": POLICY_SCHEMA,
        "plan_sha256": digest(encoded(plan)),
        "global_cash_reserve": _decimal((D(1) - cfg["max_allocation"]).quantize(D("0.000001"), rounding=ROUND_FLOOR)),
        "asset_cash_vote": "0.2",
        "max_slot_vote": "0.4",
        "max_active_slots": min(3, plan["top_k"]),
        "pool_limit": 8,
        "max_signal_overlap": "0.8",
        "max_positive_return_correlation": "0.85",
    }


def _policy(plan, policy):
    if type(policy) is not dict or set(policy) != POLICY_FIELDS or policy["schema"] != POLICY_SCHEMA:
        raise ValueError("invalid sleeve allocation policy")
    if policy["plan_sha256"] != digest(encoded(plan)):
        raise ValueError("policy must bind exact composition plan")
    cfg = Config(**plan["config"]).values()
    reserve, cash, max_slot, overlap, corr = (
        _ratio(policy[k])
        for k in (
            "global_cash_reserve",
            "asset_cash_vote",
            "max_slot_vote",
            "max_signal_overlap",
            "max_positive_return_correlation",
        )
    )
    slots, pool = policy["max_active_slots"], policy["pool_limit"]
    if (
        type(slots) is not int
        or not 1 <= slots <= min(3, plan["top_k"])
        or type(pool) is not int
        or not slots <= pool <= MAX_POOL
        or not D(0) < cash < 1
        or not 0 < max_slot <= 1
        or not 0 < overlap < 1
        or not 0 < corr < 1
    ):
        raise ValueError("invalid bounded sleeve votes, pool or diversity limits")
    if cfg["max_allocation"] > 1 - reserve:
        raise ValueError(
            "existing declared gross cap conflicts with global cash reserve; re-mine under frozen compatible config"
        )
    slot = min(max_slot, (D(1) - cash) / slots).quantize(D("0.000001"), rounding=ROUND_FLOOR)
    if slot <= 0:
        raise ValueError("slot vote rounds to zero")
    cap = _ratio(plan["max_asset_weight"])
    weights = [_ratio(e["weight"]) for e in plan["assets"]]
    if not 0 < cap <= cfg["max_allocation"] or sum(weights) > cfg["max_allocation"] or any(w > cap for w in weights):
        raise ValueError("declared weights exceed asset/portfolio budget")
    if (
        type(plan["currency"]) is not str
        or not re.fullmatch(r"[A-Z]{3,8}", plan["currency"])
        or type(plan["rebalance_every"]) is not int
        or not 1 <= plan["rebalance_every"] <= 60
        or type(plan["risk_lookback"]) is not int
        or not 5 <= plan["risk_lookback"] <= 120
        or plan["allocation_mode"] not in MODES
    ):
        raise ValueError("invalid projected portfolio parameters")
    return slot, slots, pool, overlap, corr


@dataclass(frozen=True)
class _Path:
    identity: str
    spec: dict
    base: dict
    stress: dict
    signals: tuple[bool | None, ...]
    returns: tuple[D | None, ...]


def _candidate(snapshot, config, rec):
    strategy = ExpressionStrategy.from_spec(rec["spec"])
    compiled = strategy.compiled()
    if compiled.identity != rec["candidate"]:
        raise ValueError("mined candidate identity differs")
    base, stress = run(snapshot, config, strategy), run(snapshot, stress_config(config), strategy)
    closes = []
    signals = []
    returns = []
    previous = D(config.initial_cash)
    for bar, row in zip(snapshot.bars, stress["curve"], strict=True):
        # Observe only completed prior closes, aligned with the actual next
        # open strategy. Warm-up is unknown, not a vote for diversification.
        signals.append(compiled.signal(closes))
        closes.append(bar.close)
        equity = D(row["equity"])
        returns.append(equity / previous - 1 if previous > 0 else None)
        previous = equity
    return _Path(compiled.identity, strategy.spec(), base["metrics"], stress["metrics"], tuple(signals), tuple(returns))


def _diversity(left, right, overlap, corr):
    common = [
        (a, b, x, y)
        for a, b, x, y in zip(left.signals, right.signals, left.returns, right.returns, strict=True)
        if a is not None and b is not None and x is not None and y is not None
    ]
    union = sum(a or b for a, b, _, _ in common)
    both = sum(a and b for a, b, _, _ in common)
    jaccard = D(both) / union if union else None
    correlation = None
    if len(common) >= MIN_COMMON and len({x for _, _, x, _ in common}) > 1 and len({y for _, _, _, y in common}) > 1:
        avg_x = sum(x for _, _, x, _ in common) / len(common)
        avg_y = sum(y for _, _, _, y in common) / len(common)
        var_x = sum((x - avg_x) ** 2 for _, _, x, _ in common)
        var_y = sum((y - avg_y) ** 2 for _, _, _, y in common)
        if var_x > 0 and var_y > 0:
            correlation = sum((x - avg_x) * (y - avg_y) for _, _, x, y in common) / (var_x * var_y).sqrt()
            correlation = min(D(1), max(D(-1), correlation))
    reasons = []
    if len(common) < MIN_COMMON or jaccard is None or correlation is None:
        reasons.append("insufficient_common_ready_evidence")
    if jaccard is not None and jaccard > overlap:
        reasons.append("overlapping_active_signals")
    if correlation is not None and correlation > corr:
        reasons.append("high_positive_net_return_correlation")
    return {
        "against": right.identity,
        "common_ready_sessions": len(common),
        "signal_active_union": union,
        "signal_active_intersection": both,
        "signal_jaccard": str(jaccard) if jaccard is not None else None,
        "stressed_return_pearson": str(correlation) if correlation is not None else None,
        "reasons": reasons,
    }


def _select(snapshot, config, report, slot, slots, pool, overlap, corr):
    by_id = {r["candidate"]: r for r in report["records"]}
    accepted = []
    checks = []
    for identity in report["eligible_ranking"][:pool]:
        rec = by_id[identity]
        if len(accepted) >= slots:
            checks.append(
                {
                    "candidate": identity,
                    "training_rank": len(checks) + 1,
                    "status": "slot_limit_reached",
                    "comparisons": [],
                }
            )
            continue
        candidate = _candidate(snapshot, config, rec)
        pairs = [_diversity(candidate, x, overlap, corr) for x in accepted]
        reasons = []
        if not (_gate(candidate.base) and _gate(candidate.stress)):
            reasons.append("continuous_training_gate_failed")
        if sum(x is not None for x in candidate.signals) < MIN_COMMON:
            reasons.append("insufficient_candidate_ready_evidence")
        if any(c["reasons"] for c in pairs):
            reasons.append("pairwise_diversification_gate_failed")
        if not reasons:
            accepted.append(candidate)
        checks.append(
            {
                "candidate": identity,
                "training_rank": len(checks) + 1,
                "status": "rejected" if reasons else "selected",
                "reasons": reasons,
                "training_base_metrics": candidate.base,
                "training_double_cost_metrics": candidate.stress,
                "comparisons": pairs,
            }
        )
    cash = 1 - slot * len(accepted)
    sleeves = [{"spec": x.spec, "weight": _decimal(slot)} for x in accepted] + [
        {"spec": CASH_SPEC, "weight": _decimal(cash)}
    ]
    return sleeves, checks, [x.identity for x in accepted], cash


def _derive(plan_path, policy):
    plan = _plan(plan_path)
    config = Config(**plan["config"])
    root = plan_path.resolve().parent
    records, portfolio_assets, training = [], [], {}
    work, additional, size = 0, 0, 0
    paths = EconomicPaths()
    known_training_paths = {
        _bound_path(e[key], e[sha])
        for e in plan["assets"]
        for key, sha in (("training_csv", "training_sha256"), ("mining_report", "mining_report_sha256"))
    }
    known_training_hashes = {e[k] for e in plan["assets"] for k in ("training_sha256", "mining_report_sha256")}
    for entry in plan["assets"]:
        if (
            _bound_path(entry["evaluation_csv"], entry["evaluation_sha256"]) in known_training_paths
            or entry["evaluation_sha256"] in known_training_hashes
        ):
            raise ValueError("evaluation aliases declared training data")
    with localcontext() as ctx:
        ctx.prec = 40
        slot, slots, pool, overlap, corr = _policy(plan, policy)
        for entry in sorted(plan["assets"], key=lambda x: x["symbol"]):
            # Bind evaluation names/digests without opening, parsing, stat-ing,
            # or reading those files. Training report cannot depend on outcomes.
            _bound_path(entry["evaluation_csv"], entry["evaluation_sha256"])
            if entry["evaluation_csv"] in (entry["training_csv"], entry["mining_report"]):
                raise ValueError("evaluation path aliases a training input")
            raw = _read_bound(root, entry["training_csv"], entry["training_sha256"], 32 << 20)
            snapshot = parse(raw)
            mined, nbytes = _read_mining(root, entry)
            size += len(raw) + nbytes
            if size > MAX_INPUT_BYTES or len(snapshot.bars) > MAX_TRAIN_SESSIONS:
                raise ValueError("training allocation input bound exceeded")
            normalized, candidates = enumerate_candidates(mined["catalog"])
            work += 2 * len(candidates) * normalized["training_blocks"] * len(snapshot.bars)
            additional += 2 * pool * len(snapshot.bars)
            if work > MAX_REPLAY_WORK or additional > MAX_ADDITIONAL_WORK:
                raise ValueError("bounded allocation replay exceeded; shrink training/candidate pool")
            if (
                mined.get("source") != "user_csv"
                or mined.get("config") != plan["config"]
                or not verify_mining(snapshot, mined)
            ):
                raise ValueError("mining evidence must fully reproduce on exact training input/config")
            symbol = entry["symbol"]
            paths.add(symbol, snapshot)
            training[symbol] = snapshot
            sleeves, checks, selected, cash = _select(snapshot, config, mined, slot, slots, pool, overlap, corr)
            cap = _ratio(entry["weight"]) if plan["allocation_mode"] == "fixed" else _ratio(plan["max_asset_weight"])
            records.append(
                {
                    "symbol": symbol,
                    "training_sha256": snapshot.sha256,
                    "training_cutoff": str(snapshot.bars[-1].day),
                    "mining_receipt_sha256": mined["training_receipt_sha256"],
                    "eligible_pool_total": len(mined["eligible_ranking"]),
                    "selected_candidates": selected,
                    "active_slots": len(selected),
                    "slot_vote": _decimal(slot),
                    "cash_vote": _decimal(cash),
                    "maximum_asset_target_if_all_votes_on": _decimal(cap * (1 - cash)),
                    "sleeves": sleeves,
                    "checks": checks,
                }
            )
            portfolio_assets.append(
                {
                    "symbol": symbol,
                    "csv": entry["evaluation_csv"],
                    "sha256": entry["evaluation_sha256"],
                    "weight": entry["weight"],
                    "strategies": sleeves,
                }
            )
    portfolio = {
        "schema": PORTFOLIO_SCHEMA,
        **{
            k: plan[k]
            for k in ("currency", "config", "max_asset_weight", "rebalance_every", "risk_lookback", "allocation_mode")
        },
        "assets": portfolio_assets,
    }
    report = {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "plan_sha256": digest(encoded(plan)),
        "policy": policy,
        "minimum_common_ready_sessions": MIN_COMMON,
        "training_cutoff": max(r["training_cutoff"] for r in records),
        "assets": records,
        "portfolio_manifest": portfolio,
        "portfolio_manifest_sha256": digest(encoded(portfolio)),
        "evaluation_data_read": False,
        "evaluation_dates_verified": False,
        "local_training_only": True,
        "external_preregistration_verified": False,
        "automatic_deployment": False,
        "model_calls": 0,
        "warning": "Training-only diversification and nonredistributed slot votes. Historical correlation is descriptive, not independence or protection. Gross cap targets reserve at opening buys under existing engine; blocked exits or price drift may breach marked caps. No certified market/actual execution or portfolio recommendation.",
    }
    report["allocation_sha256"] = digest(encoded(report))
    return report, training


def allocate(plan_path: Path, policy: dict | None = None):
    return _derive(plan_path, default_policy(plan_path) if policy is None else policy)[0]


def verify(plan_path: Path, report: dict):
    try:
        return encoded(allocate(plan_path, report["policy"])) == encoded(report)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return False


def evaluate(plan_path: Path, report: dict):
    """Explicitly replay a preexisting verified allocation on later bound files.

    This is not a trusted external first-result registration. It reads no
    holdout prices until training selection is independently reproduced.
    """
    expected, training = _derive(plan_path, report["policy"])
    if encoded(expected) != encoded(report):
        raise ValueError("frozen allocation does not reproduce")
    root = plan_path.resolve().parent
    portfolio = report["portfolio_manifest"]
    prior_windows = set()
    paths = EconomicPaths()
    for symbol, snapshot in training.items():
        paths.add(symbol + ":training", snapshot)
        prior_windows.update(_window_hashes(snapshot))
    total = 0
    parts = {}
    with TemporaryDirectory(prefix="evo-sleeve-eval-") as temp:
        folder = Path(temp)
        inputs = folder / "inputs"
        inputs.mkdir()
        entries = []
        for i, asset in enumerate(portfolio["assets"]):
            raw = _read_bound(root, asset["csv"], asset["sha256"], 32 << 20)
            snap = parse(raw)
            total += len(raw)
            if (
                total > MAX_INPUT_BYTES
                or not 22 <= len(snap.bars) <= MAX_TRAIN_SESSIONS
                or str(snap.bars[0].day) <= report["training_cutoff"]
            ):
                raise ValueError("later evaluation coverage/budget not satisfied")
            warmup = max(ExpressionStrategy.from_spec(s["spec"]).compiled().warmup for s in asset["strategies"])
            if len(snap.bars) < warmup + 2:
                raise ValueError("later evaluation lacks indicator warmup")
            paths.add(asset["symbol"] + ":evaluation", snap)
            hashes = set(_window_hashes(snap))
            if hashes & prior_windows:
                raise ValueError("later evaluation reuses prior training/other evaluation price window")
            prior_windows.update(hashes)
            parts[asset["symbol"]] = asset["sha256"]
            file = inputs / f"asset-{i}.csv"
            file.write_bytes(raw)
            entries.append({**asset, "csv": str(file.relative_to(folder).as_posix())})
        path = folder / "portfolio.json"
        path.write_bytes(encoded({**portfolio, "assets": entries}))
        result = portfolio_report(path)
    return {
        "schema": EVALUATION_SCHEMA,
        "allocation_sha256": report["allocation_sha256"],
        "evaluation_data_sha256": parts,
        "portfolio": result,
        "training_selection_refrozen": True,
        "duplicate_window_observations": 22,
        "external_preregistration_verified": False,
        "automatic_deployment": False,
        "warning": "Later local fixed allocation replay only; neither price-window diversity nor hashes prove independence or prior registration, source authenticity, future returns or live eligibility.",
    }


def verify_evaluation(plan_path, allocation, result):
    try:
        return encoded(evaluate(plan_path, allocation)) == encoded(result)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for cmd in ("policy", "allocate", "verify", "evaluate", "verify-evaluation"):
        act = sub.add_parser(cmd)
        act.add_argument("--plan", type=Path, required=True)
        if cmd == "allocate":
            act.add_argument("--policy", type=Path)
        if cmd in ("verify", "evaluate", "verify-evaluation"):
            act.add_argument("--allocation", type=Path, required=True)
        if cmd == "verify-evaluation":
            act.add_argument("--result", type=Path, required=True)
        elif cmd != "verify":
            act.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "policy":
            write_report(args.out, default_policy(args.plan))
        elif args.action == "allocate":
            write_report(args.out, allocate(args.plan, read_object(args.policy) if args.policy else None))
        elif args.action == "verify":
            if not verify(args.plan, read_object(args.allocation, REPORT_LIMIT)):
                raise ValueError("allocation differs on recomputation")
            print("verified")
        elif args.action == "verify-evaluation":
            if not verify_evaluation(
                args.plan, read_object(args.allocation, REPORT_LIMIT), read_object(args.result, REPORT_LIMIT)
            ):
                raise ValueError("allocation evaluation differs on recomputation")
            print("verified")
        else:
            write_report(args.out, evaluate(args.plan, read_object(args.allocation, REPORT_LIMIT)))
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
