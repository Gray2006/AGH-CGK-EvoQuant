"""Close-to-next-open simulation with long-only integer positions and cash accounting."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from itertools import pairwise

from .data import Snapshot, number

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
        if self.kind not in {"cash", "hold", "trend"} or type(self.lookback) is not int:
            raise ValueError("unsupported strategy")
        if not 2 <= self.lookback <= 120:
            raise ValueError("lookback must be 2..120")

    def invested(self, history: list[Decimal]) -> bool:
        if self.kind == "cash":
            return False
        if self.kind == "hold":
            return bool(history)
        return len(history) >= self.lookback and history[-1] > sum(history[-self.lookback :]) / self.lookback


def _floor(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def run(snapshot: Snapshot, config: Config = Config(), strategy: Strategy = Strategy()) -> dict:
    """Signals know only closes already observed; each fill is at a later opening.
    The participation cap uses previous-session volume, not future same-day totals.
    """
    strategy.validate()
    c = config.values()
    with localcontext() as ctx:
        ctx.prec = 40
        cash = initial = money(c["initial_cash"])
        shares = 0
        high = initial
        stopped = False
        pending = False
        observed: list[Decimal] = []
        curve, orders, fills = [], [], []
        previous_volume = 0
        previous_day = None

        def cost(qty: int, price: Decimal) -> tuple[Decimal, Decimal]:
            gross = money(D(qty) * price)
            fee = money(c["fee_fixed"] + gross * c["fee_bps"] / 10000)
            return gross, fee

        for bar in snapshot.bars:
            opening_equity = money(cash + shares * bar.open)
            if previous_day is not None:
                # A session-open loss may have crossed the risk limit before any new buy.
                if (high - opening_equity) / high >= c["max_drawdown"]:
                    stopped = True
                want = pending and not stopped
                # Buy only within position cap; reduce holdings if the opening mark exceeds it.
                target = _floor(opening_equity * c["max_allocation"] / bar.open) if want else 0
                delta = target - shares
                if delta:
                    side = "buy" if delta > 0 else "sell"
                    qty_requested = abs(delta)
                    cap = _floor(D(previous_volume) * c["max_volume_fraction"])
                    qty = min(qty_requested, cap) if bar.tradable else 0
                    price = bar.open * (1 + c["slippage_bps"] / 10000 * (1 if delta > 0 else -1))
                    reason = "filled"
                    if not bar.tradable:
                        reason = "halted"
                    elif not cap:
                        reason = "participation_limit"
                    if side == "buy" and qty:
                        # Binary search affordability and marked exposure, including execution costs.
                        lo, hi = 0, qty
                        while lo < hi:
                            mid = (lo + hi + 1) // 2
                            gross, fee = cost(mid, price)
                            remaining = cash - gross - fee
                            marked = money(remaining + (shares + mid) * bar.open)
                            if remaining >= 0 and D(shares + mid) * bar.open <= marked * c["max_allocation"]:
                                lo = mid
                            else:
                                hi = mid - 1
                        qty = lo
                        if not qty:
                            reason = "cash_or_exposure_limit"
                    if side == "sell" and qty:
                        gross, fee = cost(qty, price)
                        if cash + gross - fee < 0:
                            qty = 0
                            reason = "sale_cost_exceeds_cash"
                    if qty:
                        gross, fee = cost(qty, price)
                        if side == "buy":
                            cash -= gross + fee
                            shares += qty
                        else:
                            cash += gross - fee
                            shares -= qty
                        assert cash >= 0 and shares >= 0
                        reason = "filled" if qty == qty_requested else "partial"
                        fills.append(
                            {
                                "date": bar.day.isoformat(),
                                "signal_date": previous_day,
                                "side": side,
                                "shares": qty,
                                "open": str(bar.open),
                                "price": str(price),
                                "gross": str(gross),
                                "fee": str(fee),
                                "slippage_cost": str(money(abs(price - bar.open) * qty)),
                                "cash_after": str(cash),
                                "shares_after": shares,
                            }
                        )
                    orders.append(
                        {
                            "date": bar.day.isoformat(),
                            "signal_date": previous_day,
                            "side": side,
                            "requested": qty_requested,
                            "filled": qty,
                            "reason": reason,
                            "risk_stopped": stopped,
                        }
                    )
            equity = money(cash + shares * bar.close)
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
            observed.append(bar.close)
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
        return {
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
