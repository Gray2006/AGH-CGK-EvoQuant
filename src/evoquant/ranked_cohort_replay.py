"""Conservative, fixed-policy T+1 opening-price proxy on frozen rankings."""

from __future__ import annotations

import json
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from decimal import Decimal as D
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from .report import digest, encoded

SCHEMA = "evoquant.ranked-cohort-replay/1"
CENT = D("0.01")
CAPITAL = D(20000)
LOT = 100


def _money(x):
    return format(x.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")


def _tick(x, mode=ROUND_HALF_UP):
    return x.quantize(CENT, rounding=mode)


def _band(previous, bar):
    if previous is None or bar is None or bar.upper is None:
        return None
    prior = D(str(previous.close))
    upper = max(_tick(prior * D("1.10")), _tick(prior) + CENT)
    lower = min(_tick(prior * D("0.90")), _tick(prior) - CENT)
    if lower <= 0 or upper != D(str(bar.upper)):
        return None
    op = D(str(bar.opening))
    if _tick(op) != op or not lower <= op <= upper:
        return None
    return lower, upper, op


def _commission(notional, multiplier):
    return _tick(max(D(5) * multiplier, notional * D("0.0003") * multiplier))


def _sell_fee(notional, multiplier):
    return _commission(notional, multiplier) + _tick(notional * D("0.0005") * multiplier)


def _entry_quantity(px, multiplier):
    # Affordable quantity including commission; conservative round lot.
    lots = int(CAPITAL / (px * LOT))
    while lots > 0:
        qty = lots * LOT
        if px * qty + _commission(px * qty, multiplier) <= CAPITAL:
            return qty
        lots -= 1
    return 0


def _slot(symbol, decision, entry, exit_, roster, data, multiplier):
    r = {
        "symbol": symbol,
        "status": "unresolved",
        "reason": None,
        "quantity": 0,
        "unresolved_shares": 0,
        "cash_after_buy": _money(CAPITAL),
        "net_end_cash": None,
        "buy_price": None,
        "sell_price": None,
        "buy_fee": None,
        "sell_fee": None,
        "net_pnl": None,
    }

    def no_fill(reason):
        r.update(status="cash", reason=reason, net_end_cash=_money(CAPITAL), net_pnl=_money(D(0)))
        return r

    def unresolved(reason):
        r["reason"] = reason
        return r

    if symbol is None:
        # Unfilled planned slots invalidate promotion, not treated as selected winners.
        return no_fill("unfilled_planned_slot")
    prior = data[decision].get(symbol)
    status = roster[entry].get(symbol)
    if status is None:
        return unresolved("entry_roster_missing")
    if status[1] == "suspended":
        return no_fill("entry_suspended")
    if status[1] != "normal":
        return unresolved("entry_status_untrusted")
    b = data[entry].get(symbol)
    band = _band(prior, b)
    if band is None:
        return unresolved("entry_band_or_quote_missing")
    _, upper, opening = band
    px = _tick(opening * (1 + D("0.001") * multiplier), ROUND_CEILING)
    if opening >= upper or px > upper:
        return no_fill("entry_upper_limit_block")
    quantity = _entry_quantity(px, multiplier)
    if quantity == 0:
        return no_fill("entry_unaffordable_round_lot")
    fee = _commission(px * quantity, multiplier)
    cash = CAPITAL - px * quantity - fee
    r.update(
        quantity=quantity,
        unresolved_shares=quantity,
        cash_after_buy=_money(cash),
        buy_price=_money(px),
        buy_fee=_money(fee),
    )
    status = roster[exit_].get(symbol)
    if status is None or status[1] != "normal":
        return unresolved("exit_roster_or_status_unavailable")
    band = _band(b, data[exit_].get(symbol))
    if band is None:
        return unresolved("exit_band_or_quote_missing")
    lower, _, opening = band
    sell = _tick(opening * (1 - D("0.001") * multiplier), ROUND_FLOOR)
    if opening <= lower or sell < lower:
        return unresolved("exit_lower_limit_block")
    proceeds = sell * quantity
    sell_fee = _sell_fee(proceeds, multiplier)
    final = cash + proceeds - sell_fee
    r.update(
        status="closed",
        reason="opening_proxy_closed",
        unresolved_shares=0,
        sell_price=_money(sell),
        sell_fee=_money(sell_fee),
        net_end_cash=_money(final),
        net_pnl=_money(final - CAPITAL),
    )
    return r


def _cohort(day, entry, exit_, selected, roster, data, multiplier):
    if len(selected) > ra.TOP or len(set(selected)) != len(selected):
        raise ValueError("invalid fixed ranked selection")
    slots = [
        _slot(symbol, day, entry, exit_, roster, data, multiplier)
        for symbol in [*selected, *([None] * (ra.TOP - len(selected)))]
    ]
    complete = all(x["net_pnl"] is not None for x in slots)
    pnl = sum((D(x["net_pnl"]) for x in slots if x["net_pnl"] is not None), D(0))
    return {
        "decision_date": day,
        "entry_date": entry,
        "earliest_exit_date": exit_,
        "slots": slots,
        "complete": complete,
        "net_pnl": _money(pnl) if complete else None,
        "net_return": float(pnl / (CAPITAL * ra.TOP)) if complete else None,
        "unfilled": ra.TOP - len(selected),
        "closed_fills": sum(x["status"] == "closed" for x in slots),
        "unresolved": sum(x["status"] == "unresolved" for x in slots),
    }


def _summary(cohorts):
    complete = [x["net_return"] for x in cohorts if x["complete"]]
    mean = sum(complete) / len(complete) if complete else None
    return {
        "cohorts": len(cohorts),
        "complete_cohorts": len(complete),
        "closed_fills": sum(x["closed_fills"] for x in cohorts),
        "unresolved_slots": sum(x["unresolved"] for x in cohorts),
        "unfilled_slots": sum(x["unfilled"] for x in cohorts),
        "mean_complete_cohort_net_return": round(mean, 10) if mean is not None else None,
        "mean_all_cohort_net_return": round(mean, 10) if mean is not None and len(complete) == len(cohorts) else None,
    }


def _passes(model, comparator):
    x, y = model["mean_all_cohort_net_return"], comparator["mean_all_cohort_net_return"]
    return (
        model["cohorts"] >= 8
        and model["cohorts"] == comparator["cohorts"]
        and model["closed_fills"] > 0
        and not model["unfilled_slots"]
        and not comparator["unfilled_slots"]
        and x is not None
        and y is not None
        and x > 0
        and x >= y
    )


def _evaluate(config, sessions, roster, data, ranking):
    next_two = {a: (b, c) for a, b, c in zip(sessions, sessions[1:], sessions[2:])}
    targets = {}
    for target in ms.TARGETS:
        report = ranking["models"][target]
        variants = {}
        for multiplier in (1, 2):
            model, baseline = [], []
            for d in report["holdout_days"]:
                day = d["decision_date"]
                if day not in next_two:
                    continue
                entry, exit_ = next_two[day]
                h = [x["symbol"] for x in d["heuristic_top5"]]
                baseline.append(_cohort(day, entry, exit_, h, roster, data, multiplier))
                if d["model_ranking_sha256"] is not None:
                    m = [x["symbol"] for x in d["model_top5"]]
                    model.append(_cohort(day, entry, exit_, m, roster, data, multiplier))
            sm, sh = _summary(model), _summary(baseline)
            variants[str(multiplier)] = {
                "model": sm,
                "heuristic": sh,
                "cash_comparator_return": 0,
                "pass": _passes(sm, sh),
                "model_cohorts": model,
                "heuristic_cohorts": baseline,
            }
        eligible = (
            config["dataset_kind"] == "declared_full"
            and report["rank_gate_pass"]
            and all(v["pass"] for v in variants.values())
        )
        targets[target] = {
            "rank_gate_pass": report["rank_gate_pass"],
            "proxy_policy_gate_pass": eligible,
            "variants": variants,
        }
    return targets


def replay(config, roster_raw, price_raw):
    if config.get("scope") != "mainboard":
        raise ValueError("opening proxy is limited to declared mainland normal mainboard rules")
    ranking = ra.audit(config, roster_raw, price_raw)
    sessions, roster, data, _ = ms._load(config, roster_raw, price_raw)
    return {
        "schema": SCHEMA,
        "ranking_report_sha256": digest(encoded(ranking)),
        "manifest_sha256": ranking["manifest_sha256"],
        "roster_sha256": ranking["roster_sha256"],
        "price_sha256": ranking["price_sha256"],
        "dataset_kind": config["dataset_kind"],
        "session": sessions[-1],
        "cash_per_cohort": "100000.00",
        "cash_per_slot": _money(CAPITAL),
        "calendar_excluded_decision": sessions[-2],
        "targets": _evaluate(config, sessions, roster, data, ranking),
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Opening-price proxy, illustrative costs, theoretical bands and independent cash cohorts. "
        "No order-book evidence, live trading, portfolio equity or certified returns.",
    }


def configure_parser(parser):
    ms.configure_parser(parser)


def run_cli(args):
    config = json.loads(ms._read(args.manifest, 65536), object_pairs_hook=ra._unique)
    result = replay(config, ms._read(args.roster, 160 << 20), ms._read(args.bars, 160 << 20))
    raw = encoded(result)
    if args.verify:
        if raw != ms._read(args.verify, 100 << 20):
            raise ValueError("ranked cohort report mismatch")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as f:
            f.write(raw)
        print(
            json.dumps(
                {
                    "status": "REPLAYED",
                    "policy_gates": {k: v["proxy_policy_gate_pass"] for k, v in result["targets"].items()},
                }
            )
        )
