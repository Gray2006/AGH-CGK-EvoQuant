"""Private, read-only chronological SPOT robustness pilot; no deployment or raw-data export."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
from datetime import datetime
from pathlib import Path

from .research import DEFAULT_PARAMS, WARMUP, digest, replay, validate_history


def _utc_ms(value: str) -> int:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("use explicit UTC timestamps with Z")
    t = datetime.fromisoformat(value)
    return int(t.timestamp() * 1000)


def _small_report(run):
    return {
        "total_return": run["summary"]["total_return"],
        "max_dd": run["summary"]["max_dd"],
        "n_fills": run["n_trades"],
        **({"liquidity": run["liquidity"]} if "liquidity" in run else {}),
        "open_positions": run["open_positions"],
        "ledger": run["ledger"],
        "concentration": run["concentration"],
        "snapshot_sha256": run["snapshot_sha256"],
    }


def _hold_comparator(history, initial, fee, bps):
    """Fixed equal-weight SPOT entry at first window open, mark last close; no fitted choices."""
    costs = fee, bps / 10000
    allocation = initial / len(history)
    values = []
    for rows in history.values():
        nominal = allocation / (1 + costs[0])
        quantity = nominal / (rows[0]["o"] * (1 + costs[1]))
        values.append([quantity * r["c"] for r in rows])
    marks = [initial, *(math.fsum(x) for x in zip(*values, strict=True))]
    peak, worst = initial, 0.0
    for value in marks:
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return {
        "total_return": marks[-1] / initial - 1,
        "max_dd": worst,
        "policy": "fixed equal-weight first-open purchase; entry costs; last-close mark",
    }


def multiwindow(history, plan, *, cap_prior_volume=False):
    """Freeze a single winner on the training prefix, evaluate each later window cash-reset once.

    Plan is a local declaration; this is not authenticated preregistration. The
    confirmation that a snapshot was unseen remains the researcher's responsibility.
    """
    if plan.get("schema") != "vps.spot-research-pilot/1" or plan.get("instrument_type") != "SPOT":
        raise ValueError("SPOT research plan required")
    if plan.get("bar") != "1Dutc" or plan.get("allow_short") is not False or plan.get("funding") is not None:
        raise ValueError("only UTC daily long-only reference with no funding")
    if plan.get("stress_multiplier") != 2 or plan.get("weights") != "VPS frozen default":
        raise ValueError("only fixed default weights and double-cost stress supported")
    start, cut, end = (_utc_ms(plan[k]) for k in ("start", "train_end", "end"))
    hist = validate_history(history, "1d", end)
    symbols = plan["symbols"]
    if set(symbols) != set(hist) or symbols.get("BTCUSDT") != "BTC-USDT":
        raise ValueError("declared SPOT pool and snapshot must match")
    if any(v != s.removesuffix("USDT") + "-USDT" or not s.endswith("USDT") for s, v in symbols.items()):
        raise ValueError("inconsistent SPOT symbol mapping")
    times = [r["t"] for r in next(iter(hist.values()))]
    day = 86400000
    if times[0] != start or times[-1] + day != end or any(t % day for t in times):
        raise ValueError("snapshot must match full declared UTC interval")
    if cut not in times or times.index(cut) < WARMUP + 20:
        raise ValueError("training requires >=20 bars after warmup")
    cut_index = times.index(cut)
    windows = plan["holdout_windows"]
    if not 2 <= len(windows) <= 8:
        raise ValueError("require 2..8 disjoint chronological holdouts")
    ranges = []
    prev = cut
    for first, last in windows:
        a, b = _utc_ms(first), _utc_ms(last)
        if a != prev or a not in times or (b not in times and b != end) or b - a < day * 20:
            raise ValueError("holdouts must be contiguous, chronological and >=20 days")
        ranges.append((times.index(a), times.index(b) if b != end else len(times), a, b))
        prev = b
    if prev != end:
        raise ValueError("holdouts must cover all post-training data")
    grid = plan["grid"]
    if not grid or set(grid) - set(DEFAULT_PARAMS) or any(not isinstance(v, list) or not v for v in grid.values()):
        raise ValueError("known nonempty parameter grid required")
    combo_count = math.prod(len(v) for v in grid.values())
    if combo_count > 64 or combo_count * len(times) * len(hist) > 1_000_000:
        raise ValueError("research work budget exceeded")
    opts = {
        "bar": "1d",
        "initial": plan["initial"],
        "fee_rate": plan["fee_rate"],
        "slippage_bps": plan["slippage_bps"],
        "allow_short": False,
        "cap_prior_volume": cap_prior_volume,
    }
    stress = dict(opts, fee_rate=2 * opts["fee_rate"], slippage_bps=2 * opts["slippage_bps"])
    train = {s: rows[:cut_index] for s, rows in hist.items()}
    ranked = []
    keys = sorted(grid)
    for values in itertools.product(*(grid[k] for k in keys)):
        candidate = dict(zip(keys, values, strict=True))
        a = replay(train, as_of_ms=cut, params=candidate, **opts)
        b = replay(train, as_of_ms=cut, params=candidate, **stress)
        ranked.append(
            {
                "params": candidate,
                "base_return": a["summary"]["total_return"],
                "stress_return": b["summary"]["total_return"],
                "max_drawdown": min(a["summary"]["max_dd"], b["summary"]["max_dd"]),
                "n_fills": min(a["n_trades"], b["n_trades"]),
            }
        )
        if cap_prior_volume:
            ranked[-1]["blocked_orders"] = sum(sum(run["liquidity"]["blocked"].values()) for run in (a,b))
    ranked.sort(key=lambda x: (-min(x["base_return"], x["stress_return"]), -x["max_drawdown"], digest(x["params"])))
    eligible = [r for r in ranked if not r.get("blocked_orders") and r["n_fills"] > 0 and min(r["base_return"], r["stress_return"]) >= 0]
    winner = eligible[0] if eligible else None
    holdouts = []
    for a, b, first, last in ranges:
        warm = {s: rows[a - WARMUP : b] for s, rows in hist.items()}
        actual = {s: rows[a:b] for s, rows in hist.items()}
        row = {
            "start_ms": first,
            "end_ms": last,
            "holdout_sha256": digest(actual),
            "strategy": None,
            "comparators": {
                "cash": {"total_return": 0.0, "max_dd": 0.0},
                "equal_weight_base": _hold_comparator(actual, opts["initial"], opts["fee_rate"], opts["slippage_bps"]),
                "equal_weight_stress": _hold_comparator(
                    actual, stress["initial"], stress["fee_rate"], stress["slippage_bps"]
                ),
            },
        }
        if winner is not None:
            row["strategy"] = {
                name: _small_report(replay(warm, as_of_ms=last, params=winner["params"], **o))
                for name, o in (("base", opts), ("stress", stress))
            }
        holdouts.append(row)
    result = {
        "schema": "vps.spot-window-report/1",
        "plan_sha256": digest(plan),
        "history_sha256": digest(hist),
        "train_sha256": digest(train),
        "candidate_count": len(ranked),
        "eligible_count": len(eligible),
        "selection_scope": "training_only",
        "training_candidates": ranked,
        "frozen_winner": winner,
        "holdouts": holdouts,
        "positive_all_stress_windows": bool(
            winner and all(h["strategy"]["stress"]["total_return"] > 0 for h in holdouts)
        ),
        "automatic_deployment": False,
        "external_preregistration": False,
        "limitations": [
            "local retrospective declaration; not independent preregistration",
            "daily SPOT reference, not perpetual swap execution/funding",
            "nonoverlapping cash-reset windows; warmup bars only supply features",
            "fixed historical universe may have survivorship/selection bias",
            "costs declared, not measured exchange execution; no performance promise",
        ],
    }
    result["report_sha256"] = digest(result)
    return result


def main():
    parser = argparse.ArgumentParser(description="VPS offline frozen multi-window SPOT replay")
    parser.add_argument("--history", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verify", action="store_true", help="recompute and compare existing report")
    args = parser.parse_args()
    try:
        raw = args.plan.read_bytes()
        result = multiwindow(json.loads(args.history.read_text(encoding="utf-8")), json.loads(raw))
        result["plan_file_sha256"] = hashlib.sha256(raw).hexdigest()
        if args.verify:
            if json.loads(args.output.read_text(encoding="utf-8")) != result:
                raise ValueError("report verification mismatch")
            print("verified exact reproducible report")
        else:
            with args.output.open("x", encoding="utf-8") as file:
                json.dump(result, file, indent=2, sort_keys=True, allow_nan=False)
        return 0
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        parser.exit(1, f"invalid research input: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
