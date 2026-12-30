"""Shared-cash market simulation. Decide from prior closes, fill only at session opens."""

import json
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path

from .market import load_market, load_profile
from .strategy_pool import PROFILES, votes

ZERO = D(0)


def load_basket(path):
    rows = json.loads(path.read_bytes())
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError("清单需包含 1–64 组市场规则和行情")

    def local(name, suffix):
        f = path.parent / name
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or f.suffix != suffix
            or f.is_symlink()
            or not f.is_file()
        ):
            raise ValueError("仅支持清单同目录普通文件")
        return f

    result = []
    for row in rows:
        if set(row) != {"profile", "csv"}:
            raise ValueError("需要 profile 和 csv")
        profile = load_profile(local(row["profile"], ".json"))
        result.append(load_market(local(row["csv"], ".csv"), profile))
        if sum(len(x.snapshot.bars) for x in result) > 200000:
            raise ValueError("组合数据量超限")
    return result


def simulate(markets, initial, max_names, profile, single_pct="20", reserve_pct="20"):
    cash = D(initial)
    single = D(single_pct) / 100
    reserve = D(reserve_pct) / 100
    if not (
        cash.is_finite()
        and 0 < cash <= D("1e15")
        and 0 < single <= 1
        and 0 <= reserve <= 1
        and type(max_names) is int
        and 1 <= max_names <= 64
        and profile in PROFILES
    ):
        raise ValueError("资金调度设置无效")
    data = {x.profile.instrument: x for x in markets}
    first = markets[0]
    if len(data) != len(markets) or any(
        (x.profile.market, x.profile.currency, x.sessions)
        != (first.profile.market, first.profile.currency, first.sessions)
        or any(a.day != b.day for a, b in zip(x.snapshot.bars, first.snapshot.bars, strict=True))
        for x in markets
    ):
        raise ValueError("需要同市场、同币种、交易时段一致且标的唯一")
    if first.profile.market == "CN_A" and (
        first.profile.currency != "CNY" or any(x.execution.quantity_step % 1 for x in markets)
    ):
        raise ValueError("A 股需要人民币及整数交易单位")
    held = dict.fromkeys(data, 0)
    peak = cash
    drawdown = ZERO
    frozen = []
    fills = []
    curve = []
    fees = ZERO
    stopped = False
    for i, day in enumerate(first.snapshot.bars):
        frozen = [(t, v) for t, v in frozen if t > i]
        opened = {k: x.snapshot.bars[i].open * x.execution.quantity_step for k, x in data.items()}
        equity = cash + sum(held[k] * opened[k] for k in data)
        dd = max(drawdown, 1 - equity / peak)
        stopped = stopped or dd >= D(".10")
        ranked = []
        for k, x in data.items():
            if i < 20 or stopped:
                continue
            prices = [b.close for b in x.snapshot.bars[i - 20 : i]]
            strength = sum(v == 1 for v in votes(prices).values())
            moves = [b / a - 1 for a, b in pairwise(prices)]
            risk = (sum(r * r for r in moves) / len(moves)).sqrt()
            p = x.execution
            net = prices[-1] / prices[-5] - 1 - (p.buy_fee_bps + p.sell_fee_bps + 4) / 10000
            if strength >= 2 and net > 0 and risk < D(".05"):
                ranked.append((net * strength / (risk + D(".005")), k, risk))
        weak = False
        if first.profile.market == "CN_A" and i >= 2 and len(data) >= 4:
            returns = [x.snapshot.bars[i - 1].close / x.snapshot.bars[i - 2].close - 1 for x in data.values()]
            weak = sum(r > 0 for r in returns) * 100 < 35 * len(returns) or sum(returns) <= D("-.02") * len(returns)
            if weak:
                ranked.clear()
        active = profile
        if active == "adaptive":
            active = (
                "conservative"
                if dd >= D(".03") or len(ranked) * 2 < len(data)
                else "growth"
                if dd < D(".01")
                else "balanced"
            )
        floor = max(reserve, D(PROFILES[active][0]) / 100)
        factor = D(".5") if dd >= D(".05") else D(".75") if dd >= D(".03") else D(1)
        gross = equity * (1 - floor) * factor
        budget = min(gross, equity * single * factor)
        selected = {}
        for _, k, risk in sorted(ranked, reverse=True):
            p = data[k].execution
            minimum = max(p.min_order_value, opened[k] * p.min_buy_units)
            slots = len(selected) + 1
            if (
                slots > max_names
                or minimum > min(budget, gross / slots)
                or any(v[0] > gross / slots for v in selected.values())
            ):
                continue
            selected[k] = (minimum, risk)
        targets = dict.fromkeys(data, 0)
        for k, (_, risk) in selected.items():
            limit = min(budget, gross / len(selected), equity * D(".004") / max(risk, D(".001")))
            targets[k] = int(limit / opened[k])
        for buy in (False, True):
            for k in selected if buy else sorted(data):
                delta = targets[k] - held[k]
                if not delta or (delta > 0) != buy or not i:
                    continue
                x = data[k]
                p = x.execution
                bar = x.snapshot.bars[i]
                session = p.sessions[i]
                if not bar.tradable or not (session.buy_allowed if buy else session.sell_allowed):
                    continue
                if buy and not held[k] and sum(q > 0 for q in held.values()) >= len(selected):
                    continue
                tick = p.price_tick
                price = (bar.open * (D("1.0002") if buy else D(".9998")) / tick).to_integral_value(
                    rounding=ROUND_CEILING if buy else ROUND_FLOOR
                ) * tick
                if price <= 0 or (
                    session.lower_price is not None and not session.lower_price <= price <= session.upper_price
                ):
                    continue
                qty = min(abs(delta), x.snapshot.bars[i - 1].volume // 100, p.max_order_units or abs(delta))
                rate = (p.buy_fee_bps if buy else p.sell_fee_bps) / 10000
                fixed = D(x.profile.fixed_fee)
                unit = price * p.quantity_step
                if buy:
                    spend = min(
                        cash - sum(v for _, v in frozen) - equity * floor,
                        gross - sum(held[n] * opened[n] for n in data),
                        budget - held[k] * opened[k],
                    )
                    qty = min(qty, int((spend - fixed - D(".005")) / (unit * (1 + rate))))
                if qty <= 0:
                    continue
                value = unit * qty
                if (qty < (p.min_buy_units if buy else p.min_sell_units) or value < p.min_order_value) and not (
                    not buy and qty == held[k] and p.allow_full_exit_below_minimum
                ):
                    continue
                fee = (fixed + value * rate).quantize(D(".01"), rounding=ROUND_HALF_UP)
                if not buy and fee > value:
                    continue
                proceeds = value - fee
                cash += -(value + fee) if buy else proceeds
                fees += fee
                held[k] += qty if buy else -qty
                if not buy and p.cash_release_sessions:
                    frozen.append((i + p.cash_release_sessions, proceeds))
                fills.append(
                    {
                        "date": str(day.day),
                        "symbol": k,
                        "side": "买入" if buy else "卖出",
                        "quantity": str(qty * p.quantity_step),
                        "price": str(price),
                        "value": str(value),
                        "fee": str(fee),
                    }
                )
        nav = cash + sum(held[k] * x.execution.quantity_step * x.snapshot.bars[i].close for k, x in data.items())
        peak = max(peak, nav)
        drawdown = 1 - nav / peak
        curve.append(
            {
                "date": str(day.day),
                "equity": str(nav),
                "cash": str(cash),
                "available": str(cash - sum(v for _, v in frozen)),
                "count": sum(q > 0 for q in held.values()),
                "slots": sum(q > 0 for q in targets.values()),
                "single": str(budget),
                "tier": active,
                "weak_basket": weak,
                "drawdown": str(drawdown),
            }
        )
    return {
        "schema": "evoquant.market-basket/1",
        "market": first.profile.market,
        "currency": first.profile.currency,
        "curve": curve,
        "fills": fills,
        "fees": str(fees),
        "positions": {k: str(q * data[k].execution.quantity_step) for k, q in held.items() if q},
    }


def demo_cn():
    """Three synthetic price paths with aligned calendars, never broker quotes."""
    from dataclasses import replace

    from .market import mechanism_fixtures, parse_market

    profile, raw = mechanism_fixtures(160)["CN_A"]
    header, *source = raw.decode().splitlines()
    result = []
    for offset in (0, 10, 20):
        instrument = f"DEMO-{offset}"
        rows = [header]
        for date_row, price_row in zip(source[:140], source[offset : offset + 140], strict=True):
            fields = date_row.split(",")[:6] + price_row.split(",")[6:]
            fields[1] = instrument
            rows.append(",".join(fields))
        result.append(parse_market(("\n".join(rows) + "\n").encode(), replace(profile, instrument=instrument)))
    return result
