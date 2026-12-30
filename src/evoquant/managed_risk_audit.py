"""Independent, deterministic audit contract for simulated managed-portfolio risk tiers.

This additive reference planner does not trade, choose securities, or mutate any account.
Its output is a maximum permissible simulated exposure, not a target or return forecast.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise
from pathlib import Path

from .report import digest, encoded

D = Decimal
SCHEMA = "evoquant.managed-risk-audit-input/1"
REPORT = "evoquant.managed-risk-audit-report/1"
NAMES = ("defensive", "conservative", "balanced", "growth", "aggressive")
# Illustrative fixed simulation ceilings, not calibrated financial advice.
TIER_LIMITS = (
    ("0.20", "0.10", "0.04", 10),
    ("0.40", "0.15", "0.06", 7),
    ("0.60", "0.20", "0.08", 5),
    ("0.75", "0.25", "0.10", 3),
    ("0.85", "0.30", "0.12", 1),
)
LIMIT_KEYS = {"max_allocation", "max_asset_weight", "max_drawdown", "rebalance_every"}
ROW_KEYS = {"session", "open_at", "close_at", "available_at", "quality", "closes", "equity", "source_sha256"}


def _fields(value, keys):
    if type(value) is not dict or set(value) != keys:
        raise ValueError(f"expected fields: {sorted(keys)}")


def _decimal(value, *, ratio=False, allow_zero=False):
    if type(value) is not str or len(value) > 24 or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,8})?", value):
        raise ValueError("explicit positive bounded decimal string required")
    x = D(value)
    if not (0 <= x if allow_zero else 0 < x) or x > (1 if ratio else D("1000000000000")):
        raise ValueError("decimal out of range")
    return x


def _stamp(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("explicit UTC second timestamp required")
    return datetime.fromisoformat(value)


def _session(value):
    if type(value) is not str:
        raise ValueError("session ISO date required")
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("noncanonical ISO date")
    return result


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("integer outside bound")
    return value


def _limits(value):
    _fields(value, LIMIT_KEYS)
    out = {k: _decimal(value[k], ratio=True) for k in LIMIT_KEYS - {"rebalance_every"}}
    out["rebalance_every"] = _int(value["rebalance_every"], 1, 60)
    if out["max_asset_weight"] > out["max_allocation"]:
        raise ValueError("single asset ceiling exceeds total ceiling")
    return out


def _effective(tier, account, override):
    allocation, concentration, drawdown, interval = TIER_LIMITS[tier]
    result = {
        "max_allocation": min(D(allocation), account["max_allocation"], override["max_allocation"]),
        "max_asset_weight": min(D(concentration), account["max_asset_weight"], override["max_asset_weight"]),
        "max_drawdown": min(D(drawdown), account["max_drawdown"], override["max_drawdown"]),
        "rebalance_every": max(interval, account["rebalance_every"], override["rebalance_every"]),
    }
    result["max_asset_weight"] = min(result["max_asset_weight"], result["max_allocation"])
    return result


def _inputs(manifest):
    _fields(manifest, {"schema", "mode", "account_limits", "overrides", "lookback", "confirmations", "symbols", "rows"})
    if manifest["schema"] != SCHEMA or manifest["mode"] not in (*NAMES, "dynamic"):
        raise ValueError("unsupported managed risk audit schema/mode")
    account = _limits(manifest["account_limits"])
    override = _limits(manifest["overrides"])
    if any(override[k] > account[k] for k in LIMIT_KEYS - {"rebalance_every"}) or override["rebalance_every"] < account["rebalance_every"]:
        raise ValueError("override cannot widen account limits")
    lookback = _int(manifest["lookback"], 5, 60)
    confirmations = _int(manifest["confirmations"], 2, 10)
    symbols = manifest["symbols"]
    if type(symbols) is not list or not 2 <= len(symbols) <= 8 or any(type(s) is not str or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,31}", s) for s in symbols) or symbols != sorted(set(symbols)):
        raise ValueError("2..8 unique canonical sorted symbols required")
    rows = manifest["rows"]
    if type(rows) is not list or not 2 <= len(rows) <= 2000:
        raise ValueError("2..2000 explicit synchronized session rows required")
    parsed = []
    for row in rows:
        _fields(row, ROW_KEYS)
        day = _session(row["session"])
        opening, closing = _stamp(row["open_at"]), _stamp(row["close_at"])
        if opening.date() != day or not opening < closing or closing - opening > timedelta(days=1):
            raise ValueError("invalid explicit session boundary")
        if parsed and (day <= parsed[-1][0] or opening <= parsed[-1][2]):
            raise ValueError("sessions must be ordered and nonoverlapping")
        quality = row["quality"]
        if quality not in ("verified", "missing", "stale"):
            raise ValueError("unknown quality category")
        if quality == "verified":
            available = _stamp(row["available_at"])
            if available < closing:
                raise ValueError("close evidence cannot be available before close")
            _fields(row["closes"], set(symbols))
            quotes = tuple(_decimal(row["closes"][s]) for s in symbols)
            equity = _decimal(row["equity"], allow_zero=True)
            if type(row["source_sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"]):
                raise ValueError("declared source digest required")
        else:
            if any(row[k] is not None for k in ("available_at", "closes", "equity", "source_sha256")):
                raise ValueError("missing/stale evidence must not masquerade as usable numbers")
            available = quotes = equity = None
        parsed.append((day, opening, closing, available, quotes, equity))
    return account, override, lookback, confirmations, parsed


def _metrics(window, prior_peak):
    with localcontext() as ctx:
        ctx.prec = 44
        returns = [sum((b / a - 1 for a, b in zip(left[4], right[4], strict=True)), D(0)) / len(left[4]) for left, right in pairwise(window)]
        mean = sum(returns, D(0)) / len(returns)
        vol = (sum(((x - mean) ** 2 for x in returns), D(0)) / len(returns)).sqrt()
        latest, previous = window[-1], window[-2]
        breadth = D(sum(b > a for a, b in zip(previous[4], latest[4], strict=True))) / len(latest[4])
        peak = max(prior_peak, *(x[5] for x in window))
        dd = max(D(0), (peak - latest[5]) / peak) if peak else D(1)
        return vol, dd, breadth


def _target(vol, dd, breadth):
    if vol >= D("0.04") or dd >= D("0.10") or breadth < D("0.25"):
        return 0
    if vol >= D("0.025") or dd >= D("0.07") or breadth < D("0.40"):
        return 1
    if vol <= D("0.012") and dd <= D("0.025") and breadth >= D("0.70"):
        return 4
    if vol <= D("0.020") and dd <= D("0.045") and breadth >= D("0.60"):
        return 3
    return 2


def _stringify(value):
    return format(value, "f") if isinstance(value, Decimal) else value


def plan(manifest: dict) -> dict:
    account, override, lookback, confirmations, parsed = _inputs(manifest)
    dynamic = manifest["mode"] == "dynamic"
    tier = 1 if dynamic else NAMES.index(manifest["mode"])
    streak, stop = 0, False
    rows = manifest["rows"]
    policy = {k: v for k, v in manifest.items() if k != "rows"}
    recommendations = []
    peak = D(0)
    with localcontext() as ctx:
        ctx.prec = 44
        for i, current in enumerate(parsed):
            # Current-session close/equity are never examined by the decision itself.
            earlier = parsed[:i]
            known = [x[3] is not None and x[3] < current[1] for x in earlier]
            # Bind only evidence actually available at this open, not delayed future bytes.
            prefix = digest(encoded({"policy": policy, "prior": [rows[j] if usable else {"session": rows[j]["session"], "status": "not_available"} for j, usable in enumerate(known)]}))
            # Absence, late availability or incomplete history cannot become a zero-return observation.
            window = earlier[-(lookback + 1):]
            observable = bool(earlier) and all(known)
            # Maintain the all-history equity peak, but no unobserved values can be used.
            for previous in earlier:
                if previous[3] is not None and previous[3] < current[1]:
                    peak = max(peak, previous[5])
            metrics, target, reason = None, None, "warmup_or_incomplete_evidence"
            ready = observable and len(window) == lookback + 1
            previous_tier = tier
            if ready and not stop:
                vol, dd, breadth = _metrics(window, peak)
                metrics = {"daily_volatility": _stringify(vol), "drawdown": _stringify(dd), "up_breadth": _stringify(breadth)}
                target = _target(vol, dd, breadth) if dynamic else tier
                reason = "unchanged"
                if dynamic and target < tier:
                    tier, streak, reason = target, 0, "immediate_downgrade"
                elif dynamic and target > tier:
                    streak += 1
                    if streak >= confirmations:
                        tier, streak, reason = tier + 1, 0, "confirmed_step_upgrade"
                    else:
                        reason = "awaiting_upgrade_confirmation"
                else:
                    streak = 0
            else:
                if dynamic and not stop:
                    tier = min(tier, 1)
                streak = 0
            limits = _effective(tier, account, override)
            # A known drawdown crossing can stop even during warmup or when other evidence is missing.
            if i and earlier[-1][3] is not None and earlier[-1][3] < current[1]:
                dd_known = max(D(0), (peak - earlier[-1][5]) / peak) if peak else D(1)
                if dd_known >= limits["max_drawdown"]:
                    stop = True
            if stop:
                reason = "latched_drawdown_stop"
                streak = 0
            recommendations.append({
                "session": current[0].isoformat(), "decision_at": rows[i]["open_at"],
                "last_prior_session": rows[i - 1]["session"] if i else None,
                "prior_prefix_sha256": prefix, "metrics": metrics,
                "prior_tier": NAMES[previous_tier], "tier": NAMES[tier],
                "target_tier": NAMES[target] if target is not None else None,
                "upgrade_streak": streak, "reason": reason,
                "limits": {k: _stringify(v) for k, v in sorted(limits.items())},
                "new_exposure_allowed": ready and not stop, "latched_stop": stop,
                "required_action": "risk_reduction_only" if stop else ("hold_no_new_exposure" if not ready else "apply_ceiling_only"),
            })
    return {"schema": REPORT, "manifest_sha256": digest(encoded(manifest)), "source_semantics": "declared local observations; no external authenticity or execution certification", "recommendations": recommendations}


def verify(manifest: dict, report: dict) -> bool:
    if encoded(plan(manifest)) != encoded(report):
        raise ValueError("managed risk report mismatch")
    return True


def demo():
    limits = {"max_allocation": "0.80", "max_asset_weight": "0.22", "max_drawdown": "0.12", "rebalance_every": 3}
    m = {"schema": SCHEMA, "mode": "dynamic", "account_limits": limits, "overrides": dict(limits), "lookback": 5, "confirmations": 3, "symbols": ["DEMO-A", "DEMO-B", "DEMO-C"], "rows": []}
    for i in range(25):
        day = date(2024, 1, 1) + timedelta(days=i)
        base = 100 + i if i < 17 else 117 - 5 * (i - 16)
        raw = {"session": day.isoformat(), "open_at": f"{day}T08:00:00Z", "close_at": f"{day}T15:00:00Z", "available_at": f"{day}T15:30:00Z", "quality": "verified", "closes": {"DEMO-A": str(base), "DEMO-B": str(base + 22 + i), "DEMO-C": str(base + 7)}, "equity": str(10000 + 10 * i if i < 22 else 9000), "source_sha256": digest(f"synthetic-{i}".encode())}
        m["rows"].append(raw)
    return m


def _read(path, *, max_bytes=8 * 1024 * 1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > max_bytes:
        raise ValueError("regular bounded JSON file required")
    def strict(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate JSON key")
            out[k] = v
        return out
    return json.loads(path.read_bytes(), object_pairs_hook=strict)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--demo-out", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--verify", type=Path)
    a = p.parse_args(argv)
    if a.demo_out and not (a.manifest or a.out or a.verify):
        with a.demo_out.open("xb") as f:
            f.write(encoded(demo()))
        return 0
    if not a.manifest or bool(a.out) == bool(a.verify) or a.demo_out:
        p.error("choose --demo-out or --manifest with exactly one of --out/--verify")
    m = _read(a.manifest)
    if a.verify:
        verify(m, _read(a.verify))
        print("Managed risk audit replay PASS")
    else:
        with a.out.open("xb") as f:
            f.write(encoded(plan(m)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
