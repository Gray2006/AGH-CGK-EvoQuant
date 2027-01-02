"""Same-currency, integer-lot portfolio research; no broker or FX channel."""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from itertools import pairwise
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import FIELDS, Snapshot, load
from .engine import Config
from .independent_validation import _contained
from .ledger import Order, PaperLedger
from .portfolio_integrity import CONTRACT, LEGACY_CONTRACT, EconomicPaths, report_contract
from .protection import TIERS, Protection, Regime, TimedProtection, Timing
from .report import digest, encoded
from .strategy_dsl import SCHEMA as DSL_SCHEMA
from .strategy_dsl import ExpressionStrategy
from .strategy_research import _factor_work, read_object

D = Decimal
SCHEMA = "evoquant.portfolio-input/1"
REPORT_SCHEMA = "evoquant.portfolio-report/1"
MAX_ASSETS = 8
MAX_SESSIONS = 2000
MAX_SLEEVES = 4
ROTATION = "multifactor_rotation"
MODES = {ROTATION, "fixed", "equal_active", "inverse_volatility", "greedy_min_variance"}
ZERO = D(0)


@dataclass(frozen=True)
class Asset:
    symbol: str
    snapshot: Snapshot
    weight: Decimal
    sleeves: tuple[tuple[Decimal, ExpressionStrategy], ...]


def _ratio(value):
    if type(value) is not str or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", value) or len(value) > 12:
        raise ValueError("weights must be explicit decimal strings with at most six places")
    x = D(value)
    if not ZERO <= x <= 1:
        raise ValueError("weight outside 0..1")
    return x


def _minor(price):
    value = D(price) * 100
    if value != value.to_integral_value() or value < 1:
        raise ValueError("portfolio input requires positive exact minor-unit quotes")
    return int(value)


def _floor(value):
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def _identifier(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value):
        raise ValueError("invalid bounded portfolio symbol")
    return value


def load_portfolio(path: Path, *, legacy=False):
    m = read_object(path)
    if (
        set(m)
        != {
            "schema",
            "currency",
            "config",
            "max_asset_weight",
            "rebalance_every",
            "risk_lookback",
            "allocation_mode",
            "assets",
        }
        or m["schema"] != SCHEMA
    ):
        raise ValueError("invalid portfolio manifest")
    if type(m["currency"]) is not str or not re.fullmatch(r"[A-Z]{3,8}", m["currency"]):
        raise ValueError("one explicit common currency required")
    if type(m["config"]) is not dict or set(m["config"]) != set(Config.__dataclass_fields__):
        raise ValueError("freeze every engine risk/cost parameter")
    cfg = Config(**m["config"])
    c = cfg.values()
    cap = _ratio(m["max_asset_weight"])
    if not ZERO < cap <= c["max_allocation"]:
        raise ValueError("asset cap must be positive and no greater than portfolio gross cap")
    if type(m["rebalance_every"]) is not int or not 1 <= m["rebalance_every"] <= 60:
        raise ValueError("rebalance interval out of range")
    if type(m["risk_lookback"]) is not int or not 5 <= m["risk_lookback"] <= 120 or m["allocation_mode"] not in MODES:
        raise ValueError("risk lookback or allocation mode invalid")
    if legacy and m["allocation_mode"] == ROTATION:
        raise ValueError("rotation requires current portfolio contract")
    entries = m["assets"]
    if type(entries) is not list or not 2 <= len(entries) <= MAX_ASSETS:
        raise ValueError("portfolio requires 2..8 synchronized same-currency assets")
    assets = []
    names = set()
    hashes = set()
    root = path.resolve().parent
    dates = None
    work = 0
    for entry in entries:
        if type(entry) is not dict or set(entry) != {"symbol", "csv", "sha256", "weight", "strategies"}:
            raise ValueError("invalid portfolio asset")
        name = _identifier(entry["symbol"])
        p = _contained(root, entry["csv"], entry["sha256"], 32 * 1024 * 1024)
        snapshot = load(p)
        if name in names or snapshot.sha256 in hashes or snapshot.sha256 != entry["sha256"]:
            raise ValueError("duplicate or changed portfolio asset data")
        if not 2 <= len(snapshot.bars) <= MAX_SESSIONS:
            raise ValueError("portfolio session count out of range")
        d = tuple(b.day for b in snapshot.bars)
        if dates is None:
            dates = d
        elif dates != d:
            raise ValueError("portfolio sessions must align exactly; no silent forward fill")
        for b in snapshot.bars:
            _minor(b.open)
            _minor(b.close)
        sleeves = []
        declared = entry["strategies"]
        if type(declared) is not list or not 1 <= len(declared) <= MAX_SLEEVES:
            raise ValueError("asset requires 1..4 declared strategy sleeves")
        seen = set()
        for sleeve in declared:
            if type(sleeve) is not dict or set(sleeve) != {"weight", "spec"}:
                raise ValueError("invalid strategy sleeve")
            w = _ratio(sleeve["weight"])
            if w <= 0:
                raise ValueError("strategy sleeve weight must be positive")
            st = ExpressionStrategy.from_spec(sleeve["spec"])
            identity = st.compiled().identity
            if identity in seen:
                raise ValueError("duplicate bound strategy sleeve")
            seen.add(identity)
            sleeves.append((w, st))
            work += len(snapshot.bars) * _factor_work(st)
        if sum((w for w, _ in sleeves), ZERO) != 1:
            raise ValueError("strategy sleeve weights must sum to exactly one")
        assets.append(Asset(name, snapshot, _ratio(entry["weight"]), tuple(sleeves)))
        names.add(name)
        hashes.add(snapshot.sha256)
    if (
        2 * work > 20_000_000
        or sum((a.weight for a in assets), ZERO) > c["max_allocation"]
        or any(a.weight > cap for a in assets)
    ):
        raise ValueError("fixed weights exceed declared exposure or indicator work budget")
    if not legacy:
        _integrity(assets)
    return m, tuple(sorted(assets, key=lambda a: a.symbol)), c, cap


def _integrity(assets):
    paths = EconomicPaths()
    for a in assets:
        paths.add(a.symbol, a.snapshot)
    return paths.declaration()


def _legacy(contract):
    if contract not in {CONTRACT, LEGACY_CONTRACT}:
        raise ValueError("unsupported portfolio research contract")
    return contract == LEGACY_CONTRACT


@dataclass
class RiskRuntime:
    strict: bool = False
    matrices: int = 0
    settlements: int = 0
    fallbacks: int = 0


_risk_runtime = ContextVar("portfolio_risk_runtime", default=None)


@contextmanager
def rust_portfolio(*, strict=False):
    """Select the Decimal kernel within one offline simulation or replay."""
    runtime = RiskRuntime(strict)
    token = _risk_runtime.set(runtime)
    try:
        yield runtime
    finally:
        _risk_runtime.reset(token)


def _settle(cash, held, side, qty, price, fee):
    runtime = _risk_runtime.get()
    buy = side == "buy"
    if runtime is not None:
        try:
            import evo_rank

            if evo_rank.API_VERSION != 1:
                raise ValueError("risk API")
            balance, lots = evo_rank.settle_fill(cash, held, buy, qty, price, fee)
            if type(balance) is not int or type(lots) is not int or min(balance, lots) < 0:
                raise ValueError("invalid simulated balances")
        except (ImportError, OSError, TypeError, ValueError, RuntimeError, AttributeError, OverflowError):
            runtime.fallbacks += 1
            if runtime.strict:
                raise
        else:
            runtime.settlements += 1
            return balance, lots
    return cash + qty * price * (-1 if buy else 1) - fee, held + (qty if buy else -qty)


def _native_covariance(runtime, names, values, lookback):
    try:
        import evo_rank

        if evo_rank.API_VERSION != 1 or len(names) > MAX_ASSETS or not 2 <= lookback <= MAX_SESSIONS:
            raise ValueError("invalid risk matrix")
        columns = [values[name] for name in names]
        if any(type(x) is not Decimal or not x.is_finite() for col in columns for x in col):
            raise ValueError("unsupported risk value")
        upper = evo_rank.decimal_gram(columns, ZERO)
        if len(upper) != len(names)*(len(names)+1)//2 or any(
            type(x) is not Decimal or not x.is_finite() for x in upper
        ):
            raise ValueError("invalid covariance response")
        raw = {}
        products = iter(upper)
        for i, a in enumerate(names):
            for b in names[i:]:
                v = next(products) / (lookback-1)
                if a == b and v < ZERO:
                    raise ValueError("negative variance")
                raw[a, b] = raw[b, a] = max(v, D("0.00000001")) if a == b else v * D("0.8")
    except (ImportError, OSError, TypeError, ValueError, RuntimeError, AttributeError, OverflowError):
        runtime.fallbacks += 1
        if runtime.strict:
            raise
        return None
    runtime.matrices += 1
    return {(a, b): raw[a, b] for a in names for b in names}


def covariance(histories, lookback):
    """Trailing paired simple returns, 20% off-diagonal shrinkage plus variance floor."""
    names = sorted(histories)
    if any(len(histories[n]) < lookback + 1 for n in names):
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        values = {}
        for name in names:
            prices = histories[name][-lookback - 1 :]
            r = [b / a - 1 for a, b in pairwise(prices)]
            avg = sum(r, ZERO) / lookback
            values[name] = [x - avg for x in r]
        runtime = _risk_runtime.get()
        if (runtime is None and len(names) == MAX_ASSETS and 250 <= lookback <= MAX_SESSIONS
                and os.getenv("EVOQUANT_DISABLE_NATIVE") != "1"):
            # Matrix only. Do not enable the settlement backend implicitly.
            runtime = RiskRuntime()
        if runtime is not None and names:
            matrix = _native_covariance(runtime, names, values, lookback)
            if matrix is not None:
                return matrix
        result = {}
        for a in names:
            for b in names:
                v = sum((x * y for x, y in zip(values[a], values[b], strict=True)), ZERO) / (lookback - 1)
                result[a, b] = max(v, D("0.00000001")) if a == b else v * D("0.8")
        return result


def _proportional(scores, caps, budget):
    out = {n: ZERO for n in scores}
    remaining = budget
    active = {n for n in scores if scores[n] > 0 and caps[n] > 0}
    while active and remaining > 0:
        total = sum((scores[n] for n in sorted(active)), ZERO)
        saturated = [n for n in sorted(active) if remaining * scores[n] / total >= caps[n] - out[n]]
        if not saturated:
            for n in sorted(active):
                out[n] = min(caps[n], out[n] + remaining * scores[n] / total)
            break
        for n in saturated:
            piece = caps[n] - out[n]
            out[n] += piece
            remaining -= piece
            active.remove(n)
    return out


def _round_weights(values):
    # Round down rather than allow Decimal division residue above an exposure cap.
    return {n: w.quantize(D("0.000000000001"), rounding=ROUND_FLOOR) for n, w in values.items()}


def rotation_scores(votes, histories, lookback):
    """Prior closes only. Equal-weight ordinal factors, ties receive the same midrank."""
    if any(len(histories[n]) <= lookback for n in votes):
        return dict.fromkeys(votes, ZERO)
    factors = {}
    for name in sorted(votes):
        if votes[name] <= 0:
            continue
        prices = histories[name][-lookback - 1 :]
        momentum = prices[-1] / prices[0] - 1
        if momentum <= 0:
            continue
        downside = sum((min(ZERO, b / a - 1) ** 2 for a, b in pairwise(prices)), ZERO)
        underwater = prices[-1] / max(prices) - 1
        factors[name] = (momentum, underwater, -downside)
    scores = dict.fromkeys(votes, ZERO)
    for name, row in factors.items():
        # Twice the one-based midrank. Avoid arbitrary tie breaks by symbol.
        points = sum(
            1 + sum(int(other[i] < x) + int(other[i] <= x) for other in factors.values()) for i, x in enumerate(row)
        )
        scores[name] = votes[name] * points
    return scores


def allocate(assets, votes, histories, mode, gross, cap, lookback):
    names = sorted(votes)
    if mode == "fixed":
        return _round_weights({a.symbol: a.weight * votes[a.symbol] for a in assets}), "fixed_sleeve_votes"
    caps = {n: cap * votes[n] for n in names}
    budget = min(gross, sum(caps.values(), ZERO))
    if mode == "equal_active":
        return _round_weights(_proportional(votes, caps, budget)), "equal_active"
    if mode == ROTATION:
        if any(len(histories[n]) <= lookback for n in names):
            return dict.fromkeys(names, ZERO), "risk_warmup"
        scores = rotation_scores(votes, histories, lookback)
        reason = ROTATION if any(scores.values()) else "rotation_cash"
        return _round_weights(_proportional(scores, caps, budget)), reason
    cov = covariance(histories, lookback)
    if cov is None:
        return {n: ZERO for n in names}, "risk_warmup"
    if mode == "inverse_volatility":
        scores = {n: votes[n] / cov[n, n].sqrt() for n in names}
        return _round_weights(_proportional(scores, caps, budget)), "inverse_volatility"
    # Greedy allocation in bounded 1pp increments; heuristic, not certified global optimum.
    weights = {n: ZERO for n in names}
    remaining = budget
    while remaining > 0:
        choices = []
        for n in names:
            step = min(D("0.01"), remaining, caps[n] - weights[n])
            if step > 0:
                marginal = 2 * sum((weights[k] * cov[n, k] for k in names), ZERO) + step * cov[n, n]
                choices.append((marginal, n, step))
        if not choices:
            break
        _, name, step = min(choices)
        weights[name] += step
        remaining -= step
    return _round_weights(weights), "greedy_shrunk_min_variance"


def _votes(assets, histories):
    out = {}
    for asset in assets:
        ready = []
        for w, st in asset.sleeves:
            signal = st.compiled().signal(histories[asset.symbol])
            ready.append((w, signal))
        out[asset.symbol] = sum((w for w, s in ready if s is True), ZERO)
    return out


def _simulate(
    manifest, assets, c, cap, *, stress=False, benchmark=False, legacy=False, managed=False, matched_warmup=False
):
    with localcontext() as ctx:
        ctx.prec = 40
        names = [a.symbol for a in assets]
        initial = _minor(c["initial_cash"])
        book = PaperLedger(manifest["currency"], initial)
        cash = initial
        holdings = dict.fromkeys(names, 0)
        timed = managed == "动态择时"
        guard_type = TimedProtection if timed else Protection
        guards = {n: guard_type() for n in names} if managed else {}
        histories = {n: [] for n in names}
        targets = {n: ZERO for n in names}
        high = initial
        stopped = False
        fills = []
        orders = []
        curve = []
        gross_cap = c["max_allocation"]
        asset_ceiling = cap
        regime = Timing() if timed else Regime()
        mode = manifest["allocation_mode"]
        costs = 2 if stress else 1

        def fee(q, price):
            return int(
                (D(c["fee_fixed"]) * 100 * costs + D(q * price) * c["fee_bps"] * costs / 10000).to_integral_value(
                    rounding=ROUND_HALF_UP
                )
            )

        for i, bars in enumerate(zip(*(a.snapshot.bars for a in assets), strict=True)):
            if managed:
                status = (
                    regime.before_open(histories, D(curve[-1]["drawdown"]) if curve else ZERO)
                    if timed or managed == "动态"
                    else {"tier": managed, "reason": "固定档"}
                )
                limits = ("0", "0", "0") if status["tier"] == "空仓" else TIERS[status["tier"]]
                gross_cap = min(c["max_allocation"], D(limits[0]))
                cap = min(asset_ceiling, D(limits[1]), gross_cap)
                status.update({"gross": str(gross_cap), "single": str(cap)})
            day = str(bars[0].day)
            open_marks = {a.symbol: _minor(b.open) for a, b in zip(assets, bars, strict=True)}
            close_marks = {a.symbol: _minor(b.close) for a, b in zip(assets, bars, strict=True)}
            opening = book.equity(open_marks)
            if D(high - opening) / high >= c["max_drawdown"]:
                stopped = True
            votes = _votes(assets, histories) if i and not benchmark else dict.fromkeys(names, ZERO)
            regular = i > 0 and (i - 1) % manifest["rebalance_every"] == 0
            reason = "no_rebalance"
            if i and regular:
                if benchmark:
                    budget = min(gross_cap, cap * len(names))
                    targets = _round_weights({n: budget / len(names) for n in names})
                    reason = "equal_hold_benchmark"
                elif matched_warmup and i <= manifest["risk_lookback"]:
                    reason = "risk_warmup"
                else:
                    targets, reason = allocate(
                        assets, votes, histories, mode, gross_cap, cap, manifest["risk_lookback"]
                    )
            if managed:
                targets = {n: min(cap, t) for n, t in targets.items()}
                total = sum(targets.values(), ZERO)
                if total > gross_cap:
                    targets = _round_weights({n: t * gross_cap / total for n, t in targets.items()})
            if stopped:
                targets = dict.fromkeys(names, ZERO)
                reason = "drawdown_stop"
            if timed:
                if stopped:
                    status.update(reason="回撤停机", gross="0", single="0", tier="空仓", hold_limit=0)
                if not gross_cap and not stopped:
                    reason = "timing_cash"
                for guard in guards.values():
                    if guard.basis and not guard.trigger and (not gross_cap or guard.sessions >= status["hold_limit"]):
                        guard.trigger = "time_exit" if gross_cap else "timing_cash"
                        guard.trigger_day = curve[-1]["date"]
            desired = {}
            for n in names:
                current = holdings[n]
                if stopped:
                    target = 0
                elif regular:
                    target = _floor(D(opening) * targets[n] / open_marks[n])
                else:
                    # No new buy outside rebalance. Daily cap correction on adverse mark drift.
                    target = min(current, _floor(D(opening) * cap / open_marks[n]))
                if managed:
                    if guards[n].trigger or guards[n].cooldown:
                        target = 0
                    elif regular and current and target and abs(target - current) * 20 < target:
                        target = min(current, _floor(D(opening) * cap / open_marks[n]))
                desired[n] = target
            total_desired = sum(desired[n] * open_marks[n] for n in names)
            if total_desired > D(opening) * gross_cap:
                ratio = D(opening) * gross_cap / total_desired
                desired = {n: _floor(D(q) * ratio) for n, q in desired.items()}
                if not regular and not stopped:
                    reason = "gross_cap_correction"
            if i:
                for side in ("sell", "buy"):
                    for asset, b in zip(assets, bars, strict=True):
                        n = asset.symbol
                        delta = desired[n] - holdings[n]
                        if (side == "buy" and delta <= 0) or (side == "sell" and delta >= 0):
                            continue
                        if managed:
                            guard_state = guards[n].snapshot()
                            decision = "drawdown_stop" if stopped else guards[n].trigger or reason
                        request = abs(delta)
                        previous = asset.snapshot.bars[i - 1]
                        ceiling = (
                            min(request, _floor(D(previous.volume) * c["max_volume_fraction"])) if b.tradable else 0
                        )
                        tick_multiplier = 1 + c["slippage_bps"] * costs / 10000 * (1 if side == "buy" else -1)
                        price = max(
                            1,
                            int(
                                (D(open_marks[n]) * tick_multiplier).to_integral_value(
                                    rounding=ROUND_CEILING if side == "buy" else ROUND_FLOOR
                                )
                            ),
                        )
                        qty = ceiling
                        if side == "buy" and qty:

                            def affordable(
                                q, price=price, n=n, open_marks=open_marks, cash=cash, cap=cap, gross_cap=gross_cap
                            ):
                                f = fee(q, price)
                                after_cash = cash - q * price - f
                                after_equity = after_cash + sum(
                                    (holdings[k] + (q if k == n else 0)) * open_marks[k] for k in names
                                )
                                after_gross = sum((holdings[k] + (q if k == n else 0)) * open_marks[k] for k in names)
                                return (
                                    after_cash >= 0
                                    and after_equity > 0
                                    and D(after_gross) <= D(after_equity) * gross_cap
                                    and (
                                        D((holdings[n] + q) * open_marks[n]) <= D(after_equity) * cap
                                        if legacy
                                        else all(
                                            D((holdings[k] + (q if k == n else 0)) * open_marks[k])
                                            <= D(after_equity) * cap
                                            for k in names
                                        )
                                    )
                                )

                            lo, hi = 0, qty
                            while lo < hi:
                                mid = (lo + hi + 1) // 2
                                if affordable(mid):
                                    lo = mid
                                else:
                                    hi = mid - 1
                            qty = lo
                        if side == "sell" and qty and qty * price < fee(qty, price):
                            qty = 0
                        if qty:
                            transaction_fee = fee(qty, price)
                            order_id = f"{i}:{n}:{side}"
                            book.submit(order_id, Order(n, side, qty, price, transaction_fee))
                            book.fill(order_id, price)
                            # Independent simulated balance, reconciled against PaperLedger below.
                            cash, holdings[n] = _settle(cash, holdings[n], side, qty, price, transaction_fee)
                            if (
                                cash != book.available
                                or any(holdings[k] != book.holdings(k) for k in names)
                                or cash < 0
                                or min(holdings.values()) < 0
                            ):
                                raise ValueError("portfolio paper ledger reconciliation failed")
                            opening_evidence = {}
                            if not legacy:
                                open_equity = book.equity(open_marks)
                                open_gross = sum(holdings[k] * open_marks[k] for k in names)
                                cap_ok = (
                                    open_equity > 0
                                    and D(open_gross) <= D(open_equity) * gross_cap
                                    and all(D(holdings[k] * open_marks[k]) <= D(open_equity) * cap for k in names)
                                )
                                if side == "buy" and not cap_ok:
                                    raise ValueError("post-buy portfolio open cap reconciliation failed")
                                opening_evidence = {
                                    "open_equity_after_minor": open_equity,
                                    "open_gross_after_minor": open_gross,
                                    "open_marked_asset_values_after_minor": {
                                        k: holdings[k] * open_marks[k] for k in names
                                    },
                                    "open_caps_satisfied_after_fill": cap_ok,
                                }
                            if managed:
                                guards[n].fill(
                                    holdings[n] - qty if side == "buy" else holdings[n] + qty,
                                    holdings[n],
                                    D(price) / 100,
                                )
                                opening_evidence.update(
                                    {"decision": decision, "protection": guard_state, "order_id": order_id}
                                )
                            fills.append(
                                {
                                    **opening_evidence,
                                    "date": day,
                                    "signal_date": str(previous.day),
                                    "symbol": n,
                                    "side": side,
                                    "quantity": qty,
                                    "price_minor": price,
                                    "fee_minor": transaction_fee,
                                    "slippage_minor": abs(price - open_marks[n]) * qty,
                                    "cash_after_minor": cash,
                                    "position_after": holdings[n],
                                }
                            )
                        orders.append(
                            {
                                "date": day,
                                "signal_date": str(previous.day),
                                "symbol": n,
                                "side": side,
                                "requested": request,
                                **(
                                    {"decision": decision, "protection": guard_state, "order_id": f"{i}:{n}:{side}"}
                                    if managed
                                    else {}
                                ),
                                "filled": qty,
                                "reason": "filled"
                                if qty == request
                                else "partial"
                                if qty
                                else "halted"
                                if not b.tradable
                                else "volume_cash_or_risk_limit",
                            }
                        )
            equity = book.equity(close_marks)
            if equity != cash + sum(holdings[n] * close_marks[n] for n in names):
                raise ValueError("close equity reconciliation failed")
            high = max(high, equity)
            drawdown = D(high - equity) / high
            if drawdown >= c["max_drawdown"]:
                stopped = True
            weights = {n: D(holdings[n] * close_marks[n]) / equity if equity else ZERO for n in names}
            exposure = sum(weights.values(), ZERO)
            curve.append(
                {
                    "date": day,
                    "equity_minor": equity,
                    "cash_minor": cash,
                    "positions": dict(holdings),
                    "weights": {n: str(w) for n, w in weights.items()},
                    "target_weights": {n: str(w) for n, w in targets.items()},
                    "execution_target_shares": desired,
                    **(
                        {
                            "rotation_scores": {
                                k: str(v)
                                for k, v in rotation_scores(votes, histories, manifest["risk_lookback"]).items()
                            }
                        }
                        if mode == ROTATION and regular and not benchmark and i > manifest["risk_lookback"]
                        else {}
                    ),
                    "prior_close_votes": {n: str(v) for n, v in votes.items()},
                    "gross": str(exposure),
                    "drawdown": str(drawdown),
                    "reason": reason,
                    "risk_stopped": stopped,
                    "mark_cap_breach": exposure > gross_cap or any(w > cap for w in weights.values()),
                }
            )
            for a, b in zip(assets, bars, strict=True):
                histories[a.symbol].append(b.close)
                if managed:
                    guards[a.symbol].close(histories[a.symbol], day)
            if managed:
                if timed:
                    status["actual_cash"] = not any(holdings.values())
                    status["exit_pending"] = any(holdings[n] and (stopped or guards[n].trigger) for n in names)
                curve[-1]["regime"] = status
                curve[-1]["protection"] = {n: g.snapshot() for n, g in guards.items()}
            book.advance()
        equity_series = [initial] + [x["equity_minor"] for x in curve]
        changes = [D(b) / a - 1 for a, b in pairwise(equity_series) if a > 0]
        avg = sum(changes, ZERO) / len(changes)
        variance = sum(((x - avg) ** 2 for x in changes), ZERO) / max(1, len(changes) - 1)
        concentration = []
        for row in curve:
            weights = [D(x) for x in row["weights"].values()]
            gross = sum(weights, ZERO)
            concentration.append(sum(((w / gross) ** 2 for w in weights), ZERO) if gross else ZERO)
        final_cov = covariance(histories, manifest["risk_lookback"])
        return {
            "metrics": {
                "end_equity_minor": curve[-1]["equity_minor"],
                "net_return": str(D(curve[-1]["equity_minor"]) / initial - 1),
                "max_drawdown": str(max(D(x["drawdown"]) for x in curve)),
                "fees_minor": sum(f["fee_minor"] for f in fills),
                "slippage_minor": sum(f["slippage_minor"] for f in fills),
                "fills": len(fills),
                **(
                    {}
                    if legacy
                    else {
                        "post_buy_cap_breach_fills": sum(
                            f["side"] == "buy" and not f["open_caps_satisfied_after_fill"] for f in fills
                        ),
                    }
                ),
                "risk_stopped": stopped,
                "daily_net_equity_volatility": str(variance.sqrt()),
                "annualized_volatility_252_assumption": str((variance * 252).sqrt()),
                "maximum_marked_gross_weight": str(max(D(x["gross"]) for x in curve)),
                "maximum_marked_single_asset_weight": str(max(D(w) for x in curve for w in x["weights"].values())),
                "maximum_invested_concentration_hhi": str(max(concentration)),
                "end_positions": curve[-1]["positions"],
                "marked_cap_breach_sessions": sum(x["mark_cap_breach"] for x in curve),
                "turnover_over_initial_cash": str(D(sum(f["price_minor"] * f["quantity"] for f in fills)) / initial),
            },
            "curve": curve,
            "final_trailing_covariance_descriptive": None
            if final_cov is None
            else {a: {b: str(final_cov[a, b]) for b in names} for a in names},
            "fills": fills,
            "orders": orders,
            "ledger_reconciled_sessions": len(curve),
        }


def portfolio_report(path: Path, *, contract=CONTRACT):
    legacy = _legacy(contract)
    m, assets, c, cap = load_portfolio(path, legacy=legacy)
    result = _simulate(m, assets, c, cap, legacy=legacy)
    stressed = _simulate(m, assets, c, cap, stress=True, legacy=legacy)
    benchmark = _simulate(m, assets, c, cap, benchmark=True, legacy=legacy)
    benchmark_cost = _simulate(m, assets, c, cap, benchmark=True, stress=True, legacy=legacy)
    return {
        **(
            {}
            if legacy
            else {
                "research_contract": CONTRACT,
                "data_integrity": _integrity(assets),
                "execution_integrity": {
                    "all_asset_caps_after_each_buy": True,
                    "opening_cap_evidence_per_fill": True,
                    "sell_and_price_drift_may_breach_caps": True,
                    "portfolio_risk_stop_observed_at_open_and_close_not_intrabar": True,
                },
            }
        ),
        "schema": REPORT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(m)),
        "manifest": m,
        "results": {
            "base": result,
            "double_cost": stressed,
            "equal_hold_benchmark": benchmark,
            "equal_hold_double_cost": benchmark_cost,
        },
        "cash_benchmark_net_return": "0",
        "model_calls": 0,
        "automatic_deployment": False,
        "warning": "Same-currency generic integer-lot simulation with immediate settlement, no FX or exchange-certified rules. Only prior closes/volumes set targets. Costs and blocked exits may leave mark-to-market cap breaches. Greedy covariance allocation is a heuristic, not a certified optimum or investment advice.",
    }


def verify_portfolio(path, report):
    return encoded(portfolio_report(path, contract=report_contract(report))) == encoded(report)


def write_demo(root: Path):
    root.mkdir(parents=True, exist_ok=False)
    entries = []
    for j in range(3):
        rows = [",".join(FIELDS)]
        price = D(80 + 20 * j)
        for i in range(240):
            day = date(2020, 1, 1) + timedelta(days=i)
            delta = D(((i // 20 + j) % 4 - 1) * (j + 1) + (i % 3 - 1)) / 10
            closing = max(D(10), price + delta)
            rows.append(f"{day},{price},{closing},100000,1")
            price = closing
        p = root / f"asset-{j}.csv"
        raw = ("\n".join(rows) + "\n").encode()
        p.write_bytes(raw)
        entries.append(
            {
                "symbol": f"DEMO{j}",
                "csv": p.name,
                "sha256": digest(raw),
                "weight": "0.25",
                "strategies": [
                    {
                        "weight": "0.6",
                        "spec": {"schema": DSL_SCHEMA, "expression": "close > sma(10)", "parameters": {}},
                    },
                    {
                        "weight": "0.4",
                        "spec": {"schema": DSL_SCHEMA, "expression": "momentum(5) > 0", "parameters": {}},
                    },
                ],
            }
        )
    from dataclasses import asdict

    m = {
        "schema": SCHEMA,
        "currency": "USD",
        "config": asdict(Config(max_allocation="0.9")),
        "max_asset_weight": "0.4",
        "rebalance_every": 5,
        "risk_lookback": 20,
        "allocation_mode": "greedy_min_variance",
        "assets": entries,
    }
    path = root / "manifest.json"
    path.write_bytes(encoded(m))
    return path


STUDY_INPUT_SCHEMA = "evoquant.portfolio-study-input/1"
STUDY_SCHEMA = "evoquant.portfolio-study/1"


def default_study():
    return {
        "schema": STUDY_INPUT_SCHEMA,
        "modes": ["fixed", "equal_active", "inverse_volatility", "greedy_min_variance"],
        "rebalance_intervals": [5],
        "min_train": 80,
        "test_size": 60,
        "gap": 1,
    }


def portfolio_study(path: Path, study: dict, *, contract=CONTRACT):
    """Fixed training-only allocator competition, independent chronological cash-start tests."""
    import itertools
    from dataclasses import replace

    legacy = _legacy(contract)
    m, assets, c, cap = load_portfolio(path, legacy=legacy)
    if (
        type(study) is not dict
        or set(study) != {"schema", "modes", "rebalance_intervals", "min_train", "test_size", "gap"}
        or study["schema"] != STUDY_INPUT_SCHEMA
    ):
        raise ValueError("invalid portfolio study specification")
    modes, intervals = study["modes"], study["rebalance_intervals"]
    if (
        type(modes) is not list
        or not modes
        or any(type(x) is not str or x not in MODES for x in modes)
        or len(set(modes)) != len(modes)
    ):
        raise ValueError("invalid distinct declared allocation modes")
    if (
        type(intervals) is not list
        or not intervals
        or any(type(x) is not int or not 1 <= x <= 60 for x in intervals)
        or len(set(intervals)) != len(intervals)
    ):
        raise ValueError("invalid declared rebalance intervals")
    variants = list(itertools.product(sorted(modes), sorted(intervals)))
    if not 2 <= len(variants) <= 8:
        raise ValueError("study allows 2..8 fixed allocation configurations")
    train, test, gap = (study[k] for k in ("min_train", "test_size", "gap"))
    warmup = max(m["risk_lookback"] + 1, max(st.compiled().warmup for a in assets for _, st in a.sleeves))
    if any(type(x) is not int for x in (train, test, gap)) or min(train, test) < warmup + 2 or not 1 <= gap <= 120:
        raise ValueError("each train and test must cover full warmup + two sessions and a purge gap")
    n = len(assets[0].snapshot.bars)
    folds = [(start - gap, start, start + test) for start in range(train + gap, n - test + 1, test)]
    if not 2 <= len(folds) <= 6:
        raise ValueError("study requires 2..6 nonoverlapping holdout folds")
    if legacy and ROTATION in modes:
        raise ValueError("rotation requires current portfolio contract")
    # Reserve both cost scenarios for the frozen strategy and its matched control.
    paired_runs = 4 * len(intervals) if ROTATION in modes else 0
    work = sum(2 * len(variants) * x + (4 + paired_runs) * (z - y) for x, y, z in folds) * len(assets)
    indicators_per_session = sum(_factor_work(st) for a in assets for _, st in a.sleeves)
    factor_work = sum(2 * len(variants) * x + (2 + paired_runs) * (z - y) for x, y, z in folds) * indicators_per_session
    if work > 120_000 or factor_work > 20_000_000:
        raise ValueError("portfolio study exceeds bounded work")

    def segment(start, stop):
        return tuple(replace(a, snapshot=replace(a.snapshot, bars=a.snapshot.bars[start:stop])) for a in assets)

    def config(mode, interval):
        return {**m, "allocation_mode": mode, "rebalance_every": interval}

    def passed(x):
        net = D(x["net_return"])
        # Preserve the frozen eligibility rule for reports without the new mode.
        return x["fills"] > 0 and not x["risk_stopped"] and (net > 0 if ROTATION in modes else net >= 0)

    reports = []
    for end, start, stop in folds:
        training = segment(0, end)
        trials = []
        for mode, interval in variants:
            cfg = config(mode, interval)
            base = _simulate(cfg, training, c, cap, legacy=legacy)["metrics"]
            cost = _simulate(cfg, training, c, cap, stress=True, legacy=legacy)["metrics"]
            trials.append(
                {
                    "mode": mode,
                    "rebalance_every": interval,
                    "base": base,
                    "double_cost": cost,
                    "eligible": passed(base) and passed(cost),
                }
            )
        eligible = [t for t in trials if t["eligible"]]
        chosen = min(
            eligible,
            key=lambda t: (
                -min(D(t["base"]["net_return"]), D(t["double_cost"]["net_return"])),
                max(t["base"]["marked_cap_breach_sessions"], t["double_cost"]["marked_cap_breach_sessions"]),
                D(t["base"]["max_drawdown"]),
                t["mode"],
                t["rebalance_every"],
            ),
            default=None,
        )
        hold = segment(start, stop)
        outcomes = {}
        if chosen:
            cfg = config(chosen["mode"], chosen["rebalance_every"])
            outcomes["candidate_base"] = _simulate(cfg, hold, c, cap, legacy=legacy)["metrics"]
            outcomes["candidate_double_cost"] = _simulate(cfg, hold, c, cap, stress=True, legacy=legacy)["metrics"]
        else:
            outcomes["candidate_base"] = None
            outcomes["candidate_double_cost"] = None
        outcomes["equal_hold_benchmark"] = _simulate(m, hold, c, cap, benchmark=True, legacy=legacy)["metrics"]
        outcomes["equal_hold_double_cost"] = _simulate(m, hold, c, cap, benchmark=True, stress=True, legacy=legacy)[
            "metrics"
        ]
        # These diagnostic runs never participate in selection, even on cash fallback.
        if ROTATION in modes:
            for interval in sorted(intervals):
                for stress in (False, True):
                    scenario = "double_cost" if stress else "base"
                    for mode in (ROTATION, "equal_active"):
                        key = f"paired_{mode}_{interval}_{scenario}"
                        outcomes[key] = _simulate(
                            config(mode, interval), hold, c, cap, stress=stress, matched_warmup=True
                        )["metrics"]
        reports.append(
            {
                "train_end": end,
                "test_start": start,
                "test_end": stop,
                "train_last": str(training[0].snapshot.bars[-1].day),
                "test_first": str(hold[0].snapshot.bars[0].day),
                "training_trials": trials,
                "selected": None
                if chosen is None
                else {"mode": chosen["mode"], "rebalance_every": chosen["rebalance_every"]},
                "holdout": outcomes,
                "cash_fallback": chosen is None,
            }
        )
    return {
        **(
            {}
            if legacy
            else {
                "research_contract": CONTRACT,
                "data_integrity": _integrity(assets),
                "execution_integrity": {
                    "all_asset_caps_after_each_buy": True,
                    "opening_cap_evidence_per_fill": True,
                    "sell_and_price_drift_may_breach_caps": True,
                    "portfolio_risk_stop_observed_at_open_and_close_not_intrabar": True,
                },
            }
        ),
        "schema": STUDY_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(m)),
        "study": {**study, "modes": sorted(modes), "rebalance_intervals": sorted(intervals)},
        "train_trials": 2 * len(variants) * len(folds),
        "folds": reports,
        "automatic_deployment": False,
        "warning": "Training-only allocator selection and independent chronological reset holdouts; not independent statistical samples. Cash fallback means no candidate; no investment or deployment claim.",
    }
