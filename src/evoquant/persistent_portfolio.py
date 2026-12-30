"""Conservative single-account research replay, no live trading or external gate."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from . import net_return_policy as np
from . import ranked_cohort_replay as cr
from .report import digest, encoded

SCHEMA = "evoquant.persistent-portfolio/1"
START = D(100000)
MAX_POSITIONS = 5
SYMBOL_CAP = D("0.2")
SECTOR_CAP = D("0.4")
RESERVE = D("0.2")


def _status(roster, day, symbol):
    row = roster[day].get(symbol)
    return row[1] if row is not None else "unknown"


def _buy_quote(symbol, day, previous, roster, data, cost):
    if _status(roster, day, symbol) != "normal":
        return None, "entry_status_unavailable"
    band = cr._band(data[previous].get(symbol), data[day].get(symbol))
    if band is None:
        return None, "entry_band_or_quote_missing"
    _, upper, opening = band
    px = cr._tick(opening * (1 + D("0.001") * cost), ROUND_CEILING)
    if opening >= upper or px > upper:
        return None, "entry_upper_limit_block"
    return px, None


def _sell_quote(symbol, day, previous, roster, data, cost):
    if _status(roster, day, symbol) != "normal":
        return None, "exit_status_unavailable"
    band = cr._band(data[previous].get(symbol), data[day].get(symbol))
    if band is None:
        return None, "exit_band_or_quote_missing"
    lower, _, opening = band
    price = cr._tick(opening * (1 - D("0.001") * cost), ROUND_FLOOR)
    if opening <= lower or price < lower:
        return None, "exit_lower_limit_block"
    return price, None


def _affordable(price, budget, cost):
    lots = max(0, int(budget / (price * cr.LOT)))
    while lots:
        qty = lots * cr.LOT
        if qty * price + cr._commission(qty * price, cost) <= budget:
            return qty
        lots -= 1
    return 0


def _replay(sessions, roster, data, decisions, cost):
    """Decisions are frozen at prior close. Open quotes and prior close only for fills."""
    if cost not in (1, 2):
        raise ValueError("unsupported research cost level")
    cash = START
    positions = {}
    timeline = []
    total_fees = D(0)
    for previous, day in pairwise(sessions):
        events = []
        started = cash
        for symbol, pos in sorted(positions.copy().items()):
            if pos["entry_date"] >= day:
                raise ValueError("position must be carried from a prior session")
            if pos.get("quantity_untrusted"):
                px, reason = None, "quantity_continuity_unverified"
            else:
                px, reason = _sell_quote(symbol, day, previous, roster, data, cost)
                if reason in ("exit_status_unavailable", "exit_band_or_quote_missing"):
                    # No corporate-action reconciliation exists in this raw-bar contract.
                    pos["quantity_untrusted"] = True
            if px is None:
                events.append(
                    {"action": "hold_locked", "symbol": symbol, "quantity": pos["quantity"], "reason": reason}
                )
                continue
            proceeds = px * pos["quantity"]
            fee = cr._sell_fee(proceeds, cost)
            if cash + proceeds - fee < 0:
                events.append(
                    {
                        "action": "hold_locked",
                        "symbol": symbol,
                        "quantity": pos["quantity"],
                        "reason": "exit_fee_unaffordable",
                    }
                )
                continue
            cash += proceeds - fee
            total_fees += fee
            events.append(
                {
                    "action": "sell",
                    "symbol": symbol,
                    "quantity": pos["quantity"],
                    "price": cr._money(px),
                    "fee": cr._money(fee),
                    "entry_date": pos["entry_date"],
                    "cash_after": cr._money(cash),
                }
            )
            del positions[symbol]
        # Never budget on proceeds of blocked/unknown exits. Equity is exactly cash only when flat.
        opening_equity = cash if not positions else None
        selected = decisions.get(previous, [])
        if len(selected) > MAX_POSITIONS or len(set(selected)) != len(selected):
            raise ValueError("invalid frozen portfolio selection")
        sector_spent = defaultdict(lambda: D(0))
        if positions:
            for symbol in selected:
                events.append({"action": "skip_buy", "symbol": symbol, "reason": "unresolved_previous_exit"})
        else:
            reserve = cr._tick(opening_equity * RESERVE, ROUND_CEILING)
            for symbol in selected:
                declared = roster[previous].get(symbol)
                if declared is None or declared[1] != "normal" or declared[0].startswith("UNKNOWN-"):
                    events.append(
                        {"action": "skip_buy", "symbol": symbol, "reason": "decision_sector_or_status_untrusted"}
                    )
                    continue
                sector = declared[0]
                budget = min(
                    opening_equity * SYMBOL_CAP, opening_equity * SECTOR_CAP - sector_spent[sector], cash - reserve
                )
                if budget <= 0 or len(positions) >= MAX_POSITIONS:
                    events.append({"action": "skip_buy", "symbol": symbol, "reason": "risk_budget_exhausted"})
                    continue
                px, reason = _buy_quote(symbol, day, previous, roster, data, cost)
                if px is None:
                    events.append({"action": "skip_buy", "symbol": symbol, "reason": reason})
                    continue
                qty = _affordable(px, budget, cost)
                if not qty:
                    events.append(
                        {"action": "skip_buy", "symbol": symbol, "reason": "risk_budget_round_lot_unaffordable"}
                    )
                    continue
                fee = cr._commission(px * qty, cost)
                spent = px * qty + fee
                cash -= spent
                sector_spent[sector] += spent
                total_fees += fee
                if cash < reserve:
                    raise RuntimeError("reserve invariant violated")
                positions[symbol] = {
                    "symbol": symbol,
                    "quantity": qty,
                    "entry_date": day,
                    "decision_date": previous,
                    "sector": sector,
                    "buy_price": cr._money(px),
                    "buy_fee": cr._money(fee),
                    "quantity_untrusted": False,
                }
                events.append(
                    {
                        "action": "buy",
                        "symbol": symbol,
                        "quantity": qty,
                        "price": cr._money(px),
                        "fee": cr._money(fee),
                        "sector": sector,
                        "cash_after": cr._money(cash),
                    }
                )
        marked = []
        equity = cash
        for symbol, pos in sorted(positions.items()):
            bar = data[day].get(symbol)
            value = (
                D(str(bar.close)) * pos["quantity"]
                if bar is not None and _status(roster, day, symbol) == "normal" and not pos["quantity_untrusted"]
                else None
            )
            marked.append({**pos, "observed_close_value": cr._money(value) if value is not None else None})
            if value is None:
                equity = None
            elif equity is not None:
                equity += value
        timeline.append(
            {
                "session": day,
                "decision_date": previous,
                "frozen_selected": selected,
                "cash_before_open": cr._money(started),
                "flat_open_equity_after_exits": cr._money(opening_equity) if opening_equity is not None else None,
                "events": events,
                "cash": cr._money(cash),
                "positions": marked,
                "observed_close_equity": cr._money(equity) if equity is not None else None,
            }
        )
    last = timeline[-1] if timeline else None
    equity = last["observed_close_equity"] if last else cr._money(START)
    counts = {
        a: sum(e["action"] == a for x in timeline for e in x["events"])
        for a in ("buy", "sell", "hold_locked", "skip_buy")
    }
    return {
        "starting_cash": cr._money(START),
        "ending_cash": cr._money(cash),
        "ending_positions": last["positions"] if last else [],
        "observed_ending_equity": equity,
        "fully_liquidated": not positions,
        "fees": cr._money(total_fees),
        "realized_return_if_flat": float((cash - START) / START) if not positions else None,
        "counts": counts,
        "timeline": timeline,
    }


def _plan(config, report):
    # Holdout result is explicitly NOT used to determine a policy for those same dates.
    enabled = (
        config["dataset_kind"] == "declared_full"
        and report["weights"] is not None
        and report["summaries"]["calibration"]["pass"]
    )
    reasons = []
    if config["dataset_kind"] != "declared_full":
        reasons.append("not_declared_full")
    if report["weights"] is None:
        reasons.append("training_insufficient")
    if not report["summaries"]["calibration"]["pass"]:
        reasons.append("calibration_failed")
    choices = {
        d["decision_date"]: [x["symbol"] for x in d["model_top5"]] if enabled else []
        for d in report["records"]["holdout"]
    }
    return enabled, reasons, choices


def evaluate(config, roster_raw, price_raw):
    report = np.evaluate(config, roster_raw, price_raw)
    sessions, roster, data, _ = ms._load(config, roster_raw, price_raw)
    enabled, reasons, choices = _plan(config, report)
    start = report["blocks"][2][0] if report["blocks"][2] else sessions[-1]
    historical = sessions[sessions.index(start) :]
    variants = {str(cost): _replay(historical, roster, data, choices, cost) for cost in (1, 2)}
    return {
        "schema": SCHEMA,
        "policy_report_sha256": digest(encoded(report)),
        "manifest_sha256": report["manifest_sha256"],
        "roster_sha256": report["roster_sha256"],
        "price_sha256": report["price_sha256"],
        "dataset_kind": config["dataset_kind"],
        "pre_holdout_calibration_approval": enabled,
        "blocked_reasons": reasons,
        "holdout_gate_for_future_only": report["policy_gate_pass"],
        "noncash_proxy_observed": bool(enabled and any(x["counts"]["buy"] for x in variants.values())),
        "research_performance_gate": bool(
            enabled
            and report["policy_gate_pass"]
            and all(
                x["fully_liquidated"]
                and x["counts"]["buy"]
                and x["realized_return_if_flat"] is not None
                and x["realized_return_if_flat"] > 0
                for x in variants.values()
            )
        ),
        "variants": variants,
        "model_tokens": 0,
        "model_calls": 0,
        "warning": "Shared cash research opening-price proxy only; no broker, real fills, or investment recommendation.",
    }


def configure_parser(parser):
    ms.configure_parser(parser)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    result = evaluate(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
    raw = encoded(result)
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("persistent portfolio report mismatch")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as f:
            f.write(raw)
        print(
            json.dumps(
                {"status": "REPLAYED", "pre_holdout_calibration_approval": result["pre_holdout_calibration_approval"]}
            )
        )
