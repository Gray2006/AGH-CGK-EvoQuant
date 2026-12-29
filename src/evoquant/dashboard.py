"""Presentation-only summaries of independently replayed local simulation outputs."""

from dataclasses import dataclass
from decimal import Decimal as D

MARKETS = {
    "GENERIC": "通用",
    "CN_A": "A 股",
    "US_EQUITY": "美股",
    "HK_EQUITY": "港股",
    "CRYPTO_SPOT": "加密现货",
    "PORTFOLIO": "组合",
}


@dataclass(frozen=True)
class Snapshot:
    market: str
    currency: str
    source: str
    date: str
    equity: D
    cash: D
    holdings: D
    available: D
    drawdown: D
    exposure: D
    gross_limit: D
    concentration: D
    single_limit: D | None
    drawdown_limit: D
    stopped: bool
    rows: tuple
    series: tuple
    run: str
    unit: str = ""


def backtest_snapshot(output: dict) -> Snapshot:
    if output.get("verified") is not True:
        raise ValueError("仪表盘只接受已复验的模拟报告")
    identity = output.get("identity", {})
    market = identity.get("market", "GENERIC")
    if market not in MARKETS or market == "PORTFOLIO":
        raise ValueError("未知回测市场")
    trend = output["results"]["trend"]
    config, end = trend["config"], trend["curve"][-1]
    cash, equity = D(end["cash"]), D(end["equity"])
    holdings = equity - cash
    weight = holdings / equity if equity else D(0)
    quantity = D(str(end.get("position_quantity", end.get("shares"))))
    initial = D(config["initial_cash"])
    series = tuple(
        (key, tuple((point["date"], D(point["equity"]) / initial - 1) for point in value["curve"]))
        for key in ("trend", "hold")
        if (value := output["results"].get(key)) is not None
    )
    instrument = identity.get("instrument", "未声明标的")
    return Snapshot(
        market,
        identity.get("currency", "未声明"),
        output["source"],
        end["date"],
        equity,
        cash,
        holdings,
        D(end.get("available_cash", end["cash"])),
        D(trend["metrics"]["max_drawdown"]),
        weight,
        D(config["max_allocation"]),
        weight,
        None,
        D(config["max_drawdown"]),
        trend["metrics"]["risk_stopped"],
        ((instrument, quantity, D(end["close"]), holdings, weight),) if quantity else (),
        series,
        output["path"].name,
    )


def portfolio_snapshot(output: dict) -> Snapshot:
    if output.get("verified") is not True:
        raise ValueError("仪表盘只接受已复验的模拟报告")
    report = output["report"]
    # A study has separate reset windows, not a continuous account curve.
    if "results" not in report:
        raise ValueError("分窗研究不构成单一账户")
    manifest = report["manifest"]
    base, config = report["results"]["base"], manifest["config"]
    end = base["curve"][-1]
    equity, cash = D(end["equity_minor"]) / 100, D(end["cash_minor"]) / 100
    weights = {name: D(value) for name, value in end["weights"].items()}
    # Exact per-asset marked values come from the original frozen, independently
    # replayed input. The report stores weights, not prices; do not infer a price
    # from rounded weights or invent a quotation.
    rows = tuple(
        (name, D(qty), None, equity * weights[name], weights[name]) for name, qty in end["positions"].items() if qty
    )
    initial = D(config["initial_cash"])
    series = tuple(
        (key, tuple((point["date"], D(point["equity_minor"]) / 100 / initial - 1) for point in value["curve"]))
        for key in ("base", "equal_hold_benchmark")
        if (value := report["results"].get(key)) is not None
    )
    return Snapshot(
        "PORTFOLIO",
        manifest["currency"],
        "本地冻结组合 · 来源未独立核实",
        end["date"],
        equity,
        cash,
        equity - cash,
        cash,
        D(base["metrics"]["max_drawdown"]),
        D(end["gross"]),
        D(config["max_allocation"]),
        max(weights.values(), default=D(0)),
        D(manifest["max_asset_weight"]),
        D(config["max_drawdown"]),
        base["metrics"]["risk_stopped"],
        rows,
        series,
        output["path"].name,
    )
