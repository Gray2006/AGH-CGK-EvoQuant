"""Close-to-next-open simulation with long-only integer positions and cash accounting."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from itertools import pairwise
from typing import TYPE_CHECKING

from .data import Snapshot, number
from .protection import Protection

if TYPE_CHECKING:
    from .strategy_dsl import ExpressionStrategy

D = Decimal
CENT = D("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Config:
    initial_cash: str = "10000"
    fee_fixed: str = "1"
    fee_bps: str = "5"
    slippage_bps: str = "10"
    max_allocation: str = "0.90"
    max_drawdown: str = "0.20"
    max_volume_fraction: str = "0.01"

    def values(self) -> dict[str, Decimal]:
        fields = asdict(self)
        if any(not isinstance(value, str) for value in fields.values()):
            raise ValueError("config decimals must be strings")
        values = {key: number(value, name=key) for key, value in fields.items()}
        if values["initial_cash"] <= 0 or values["initial_cash"] != money(values["initial_cash"]):
            raise ValueError("initial_cash must be positive whole cents")
        if values["fee_fixed"] != money(values["fee_fixed"]):
            raise ValueError("fee_fixed must be whole cents")
        for key in ("fee_bps", "slippage_bps"):
            if values[key] > 1000:
                raise ValueError(f"{key} must not exceed 1000")
        for key in ("max_allocation", "max_drawdown", "max_volume_fraction"):
            if not 0 < values[key] <= 1:
                raise ValueError(f"{key} must be in (0, 1]")
        return values


@dataclass(frozen=True)
class Strategy:
    kind: str = "trend"
    lookback: int = 20

    def validate(self) -> None:
        if self.kind not in {"cash", "hold", "trend", "buffered"} or type(self.lookback) is not int:
            raise ValueError("unsupported strategy")
        if not 2 <= self.lookback <= 120:
            raise ValueError("lookback must be 2..120")

    def invested(self, history: list[Decimal], *, friction=0) -> bool:
        if self.kind == "cash":
            return False
        if self.kind == "hold":
            return bool(history)
        if len(history) < self.lookback:
            return False
        window = history[-self.lookback :]
        mean = sum(window) / self.lookback
        if self.kind == "buffered":
            movement = sum(abs(b - a) for a, b in pairwise(window)) / (len(window) - 1)
            return window[-1] > mean + max(movement / 3, window[-1] * friction)
        return history[-1] > mean


@dataclass(frozen=True)
class SessionLimits:
    buy_allowed: bool
    sell_allowed: bool
    lower_price: Decimal | None = None
    upper_price: Decimal | None = None


@dataclass(frozen=True)
class ExecutionPolicy:
    """Declared simulation constraints, not a certified exchange rule set.

    Holdings and volume are counts of quantity_step; quotes are per asset.
    """

    quantity_step: Decimal
    price_tick: Decimal
    min_order_value: Decimal
    buy_fee_bps: Decimal
    sell_fee_bps: Decimal
    cash_release_sessions: int
    annual_sessions: int
    sessions: tuple[SessionLimits, ...]
    min_buy_units: int = 1
    min_sell_units: int = 1
    max_order_units: int | None = None
    allow_full_exit_below_minimum: bool = False

    def validate(self, count: int) -> None:
        for value in (self.quantity_step, self.price_tick, self.min_order_value, self.buy_fee_bps, self.sell_fee_bps):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError("invalid market execution decimal")
        if self.quantity_step <= 0 or self.price_tick <= 0 or self.min_order_value < CENT:
            raise ValueError("invalid market quantity, tick or minimum notional")
        if self.buy_fee_bps > 1000 or self.sell_fee_bps > 1000:
            raise ValueError("market fee bps exceeds bound")
        if (
            type(self.cash_release_sessions) is not int
            or not 0 <= self.cash_release_sessions <= 5
            or type(self.annual_sessions) is not int
            or not 1 <= self.annual_sessions <= 366
            or len(self.sessions) != count
        ):
            raise ValueError("invalid settlement, annualization or session count")
        if any(type(x) is not int or x < 1 for x in (self.min_buy_units, self.min_sell_units)):
            raise ValueError("invalid minimum execution units")
        if self.max_order_units is not None and (
            type(self.max_order_units) is not int or self.max_order_units < max(self.min_buy_units, self.min_sell_units)
        ):
            raise ValueError("invalid maximum order size")
        if type(self.allow_full_exit_below_minimum) is not bool:
            raise ValueError("invalid full exit policy")
        for session in self.sessions:
            if type(session.buy_allowed) is not bool or type(session.sell_allowed) is not bool:
                raise ValueError("unknown side availability")
            a, b = session.lower_price, session.upper_price
            if (a is None) != (b is None) or (
                a is not None and (not a.is_finite() or not b.is_finite() or not 0 < a <= b)
            ):
                raise ValueError("invalid execution price band")


def _floor(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def run(
    snapshot: Snapshot,
    config: Config = Config(),
    strategy: Strategy | ExpressionStrategy = Strategy(),
    *,
    execution: ExecutionPolicy | None = None,
) -> dict:
    """Signals know only closes already observed; each fill is at a later opening.
    The participation cap uses previous-session volume, not future same-day totals.
    """
    strategy.validate()
    c = config.values()
    if execution is not None:
        execution.validate(len(snapshot.bars))
        if c["fee_bps"] != 0:
            raise ValueError("market side-specific fees require config fee_bps=0")
    unit = execution.quantity_step if execution is not None else D(1)
    with localcontext() as ctx:
        ctx.prec = 40
        cash = initial = money(c["initial_cash"])
        shares = 0
        high = initial
        stopped = False
        pending = False
        guard = Protection() if isinstance(strategy, Strategy) and strategy.kind == "buffered" else None
        if guard:
            rates = execution.buy_fee_bps + execution.sell_fee_bps if execution else 2 * c["fee_bps"]
            friction = (rates + 2 * c["slippage_bps"]) / 10000 + 2 * c["fee_fixed"] / (initial * c["max_allocation"])
            strong = False
        observed: list[Decimal] = []
        curve, orders, fills = [], [], []
        previous_volume = 0
        previous_day = None
        unsettled: list[tuple[int, Decimal]] = []

        def cost(qty: int, price: Decimal, side: str) -> tuple[Decimal, Decimal]:
            gross = money(D(qty) * price * unit)
            rate = (
                c["fee_bps"]
                if execution is None
                else (execution.buy_fee_bps if side == "buy" else execution.sell_fee_bps)
            )
            fee = money(c["fee_fixed"] + gross * rate / 10000)
            return gross, fee

        for idx, bar in enumerate(snapshot.bars):
            unsettled = [(when, amount) for when, amount in unsettled if when > idx]
            locked = sum((amount for _, amount in unsettled), D(0))
            session = execution.sessions[idx] if execution is not None else None
            opening_equity = money(cash + shares * bar.open * unit)
            if previous_day is not None:
                # A session-open loss may have crossed the risk limit before any new buy.
                if (high - opening_equity) / high >= c["max_drawdown"]:
                    stopped = True
                want = pending and not stopped
                # Buy only within position cap; reduce holdings if the opening mark exceeds it.
                target = _floor(opening_equity * c["max_allocation"] / (bar.open * unit)) if want else 0
                if guard:
                    guard_state = guard.snapshot()
                    exit_reason = "drawdown_stop" if stopped else guard.trigger
                    if exit_reason or guard.cooldown:
                        target = 0
                    elif want:
                        # Keep a buffer below the hard cap. Never delay a mandatory reduction.
                        if shares <= target and (not strong or shares * 10 >= target * 9):
                            target = shares
                        elif target:
                            target = max(1, target * 95 // 100)
                    decision = exit_reason or ("trend_exit" if not want else "entry" if not shares else "rebalance")
                delta = target - shares
                if delta:
                    side = "buy" if delta > 0 else "sell"
                    qty_requested = abs(delta)
                    cap = _floor(D(previous_volume) * c["max_volume_fraction"])
                    qty = min(qty_requested, cap) if bar.tradable else 0
                    if execution is not None and execution.max_order_units is not None:
                        qty = min(qty, execution.max_order_units)
                    price = bar.open * (1 + c["slippage_bps"] / 10000 * (1 if delta > 0 else -1))
                    reason = "filled"
                    if session is not None:
                        rounding = ROUND_CEILING if side == "buy" else ROUND_FLOOR
                        price = (price / execution.price_tick).to_integral_value(
                            rounding=rounding
                        ) * execution.price_tick
                    if not bar.tradable:
                        reason = "halted"
                    elif not cap:
                        reason = "participation_limit"
                    if qty and session is not None:
                        allowed = session.buy_allowed if side == "buy" else session.sell_allowed
                        if not allowed:
                            qty = 0
                            reason = "market_side_blocked"
                        elif price <= 0 or (
                            session.lower_price is not None and not session.lower_price <= price <= session.upper_price
                        ):
                            qty = 0
                            reason = "execution_price_outside_band"
                    if side == "buy" and qty:
                        # Binary search affordability and marked exposure, including execution costs.
                        lo, hi = 0, qty
                        while lo < hi:
                            mid = (lo + hi + 1) // 2
                            gross, fee = cost(mid, price, side)
                            remaining = cash - gross - fee
                            marked = money(remaining + (shares + mid) * bar.open * unit)
                            if (
                                remaining >= locked
                                and D(shares + mid) * bar.open * unit <= marked * c["max_allocation"]
                            ):
                                lo = mid
                            else:
                                hi = mid - 1
                        qty = lo
                        if not qty:
                            reason = "cash_or_exposure_limit"
                    if qty and execution is not None:
                        minimum = execution.min_buy_units if side == "buy" else execution.min_sell_units
                        full_exit = side == "sell" and qty == shares and execution.allow_full_exit_below_minimum
                        if qty < minimum and not full_exit:
                            qty = 0
                            reason = "below_minimum_quantity"
                    if qty and execution is not None and D(qty) * price * unit < execution.min_order_value:
                        qty = 0
                        reason = "below_minimum_notional"
                    if side == "sell" and qty:
                        gross, fee = cost(qty, price, side)
                        if cash + gross - fee < locked:
                            qty = 0
                            reason = "sale_cost_exceeds_cash"
                    if qty:
                        gross, fee = cost(qty, price, side)
                        if side == "buy":
                            cash -= gross + fee
                            shares += qty
                        else:
                            proceeds = gross - fee
                            cash += proceeds
                            shares -= qty
                            if execution is not None and execution.cash_release_sessions and proceeds > 0:
                                unsettled.append((idx + execution.cash_release_sessions, proceeds))
                                locked += proceeds
                        assert cash >= locked and shares >= 0
                        reason = "filled" if qty == qty_requested else "partial"
                        if guard:
                            guard.fill(shares - qty if side == "buy" else shares + qty, shares, price)
                        fills.append(
                            {
                                "date": bar.day.isoformat(),
                                "signal_date": previous_day,
                                "side": side,
                                **({"decision": decision, "protection": guard_state} if guard else {}),
                                "shares": qty,
                                "open": str(bar.open),
                                "price": str(price),
                                "gross": str(gross),
                                "fee": str(fee),
                                "slippage_cost": str(money(abs(price - bar.open) * qty * unit)),
                                "cash_after": str(cash),
                                "shares_after": shares,
                            }
                        )
                        if execution is not None:
                            fills[-1]["asset_quantity"] = str(unit * qty)
                            fills[-1]["position_quantity_after"] = str(unit * shares)
                            fills[-1]["available_cash_after"] = str(cash - locked)
                            fills[-1]["unsettled_cash_after"] = str(locked)
                    orders.append(
                        {
                            "date": bar.day.isoformat(),
                            "signal_date": previous_day,
                            "side": side,
                            "requested": qty_requested,
                            **({"decision": decision, "protection": guard_state} if guard else {}),
                            "filled": qty,
                            "reason": reason,
                            "risk_stopped": stopped,
                        }
                    )
            equity = money(cash + shares * bar.close * unit)
            high = max(high, equity)
            drawdown = (high - equity) / high
            if drawdown >= c["max_drawdown"]:
                stopped = True
            curve.append(
                {
                    "date": bar.day.isoformat(),
                    "cash": str(cash),
                    "shares": shares,
                    "close": str(bar.close),
                    "equity": str(equity),
                    "drawdown": str(drawdown),
                    "risk_stopped": stopped,
                }
            )
            if execution is not None:
                curve[-1]["position_quantity"] = str(unit * shares)
                curve[-1]["available_cash"] = str(cash - locked)
                curve[-1]["unsettled_cash"] = str(locked)
            observed.append(bar.close)
            if guard:
                guard.close(observed, bar.day.isoformat())
                strong = strategy.invested(observed, friction=friction)
                pending = strong or (
                    shares > 0 and observed[-1] > sum(observed[-strategy.lookback :]) / strategy.lookback
                )
                curve[-1]["protection"] = guard.snapshot()
            else:
                pending = strategy.invested(observed)
            previous_day = bar.day.isoformat()
            previous_volume = bar.volume

        equities = [initial] + [D(row["equity"]) for row in curve]
        changes = [b / a - 1 for a, b in pairwise(equities) if a > 0]
        avg = sum(changes, D(0)) / len(changes)
        var = sum((x - avg) ** 2 for x in changes) / (len(changes) - 1)
        fees = sum((D(x["fee"]) for x in fills), D(0))
        slippage = sum((D(x["slippage_cost"]) for x in fills), D(0))
        turnover = sum((D(x["gross"]) for x in fills), D(0)) / initial
        result = {
            "strategy": asdict(strategy),
            "config": asdict(config),
            "input_sha256": snapshot.sha256,
            "metrics": {
                "end_equity": str(equities[-1]),
                "net_pnl": str(equities[-1] - initial),
                "net_return": str(equities[-1] / initial - 1),
                "max_drawdown": str(max(D(x["drawdown"]) for x in curve)),
                "annualized_volatility_252_assumption": str((var * 252).sqrt()),
                "turnover_over_initial_cash": str(turnover),
                "fees": str(fees),
                "slippage_cost": str(slippage),
                "fills": len(fills),
                "risk_stopped": stopped,
                "sessions": len(curve),
                "end_shares": shares,
            },
            "curve": curve,
            "fills": fills,
            "orders": orders,
        }
        if execution is not None:
            result["metrics"].pop("annualized_volatility_252_assumption")
            result["metrics"]["annual_sessions"] = execution.annual_sessions
            result["metrics"]["annualized_volatility_assumption"] = str((var * execution.annual_sessions).sqrt())
            result["metrics"]["end_position_units"] = result["metrics"].pop("end_shares")
            result["metrics"]["end_position_quantity"] = str(unit * shares)
            for row in orders:
                row["requested_units"] = row.pop("requested")
                row["filled_units"] = row.pop("filled")
                row["requested_quantity"] = str(unit * row["requested_units"])
                row["filled_quantity"] = str(unit * row["filled_units"])
            for row in fills:
                row["execution_units"] = row.pop("shares")
                row["position_units_after"] = row.pop("shares_after")
            for row in curve:
                row["position_units"] = row.pop("shares")
        return result
