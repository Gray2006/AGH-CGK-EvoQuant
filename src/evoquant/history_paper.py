"""Frozen point-in-time history -> deterministic market engine -> reconciled paper journal."""

from __future__ import annotations

import csv
import io
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, localcontext
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .daily_quality import daily_quality
from .data import Bar
from .engine import Config, Strategy
from .history import HISTORY_FIELDS, verify_history
from .ledger import PaperLedger
from .market import FIELDS, _utc, load_profile, market_report, parse_market
from .paper import MAX_EVENTS, PaperJournal, _apply, _digest, _state
from .report import digest, encoded

HISTORY_PAPER_SCHEMA = "evoquant.history-paper/1"
DEFAULT_STRATEGY = Strategy()


def _minor(value: Decimal | str) -> int:
    with localcontext() as context:
        context.prec = 80
        amount = Decimal(value) * 100
        if not amount.is_finite() or amount != amount.to_integral_value() or amount < 0:
            raise ValueError("history bridge requires exact nonnegative minor-unit amounts")
        return int(amount)


def _lot_minor(price: Decimal | str, unit: Decimal) -> int:
    with localcontext() as context:
        context.prec = 80
        return _minor(Decimal(price) * unit)


def _calendar(raw: bytes, market: bytes) -> str:
    """Check separately supplied session rows against exactly the captured market bytes."""
    if len(raw) > 32 << 20:
        raise ValueError("calendar exceeds 32 MiB")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, [])) != FIELDS[:6]:
            raise ValueError("expected market,instrument,currency,date,open_at,close_at calendar")
        actual = csv.reader(io.StringIO(market.decode("utf-8"), newline=""), strict=True)
        next(actual)
        for row in actual:
            if next(reader, None) != row[:6]:
                raise ValueError(f"calendar mismatch at {row[3]}")
        if next(reader, None) is not None:
            raise ValueError("calendar has missing trailing history sessions")
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("malformed calendar CSV") from exc
    return digest(raw)


@dataclass(frozen=True)
class HistoryPlan:
    identity: dict
    binding: str
    groups: list[list[dict]]
    state_hashes: list[str]
    days: list[dict]
    market_run: dict
    bars: tuple[Bar, ...]


def prepare_history(
    folder: Path,
    *,
    calendar: Path | None = None,
    config: Config | None = None,
    strategy: Strategy = DEFAULT_STRATEGY,
) -> HistoryPlan:
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("history folder must be a regular frozen cache directory")
    manifest = verify_history(folder)
    history_raw = (folder / "history.csv").read_bytes()
    market_raw = (folder / "market.csv").read_bytes()
    profile = load_profile(folder / "profile.json")
    data = parse_market(market_raw, profile)
    if (digest(history_raw), data.data_sha256, data.profile_sha256) != (
        manifest["history_sha256"],
        manifest["market_sha256"],
        manifest["profile_sha256"],
    ):
        raise ValueError("history changed after verification")
    calendar_sha = None
    if calendar is not None:
        calendar = Path(calendar)
        if calendar.is_symlink() or not calendar.is_file() or calendar.stat().st_size > 32 << 20:
            raise ValueError("calendar must be a regular local CSV <=32 MiB")
        calendar_sha = _calendar(calendar.read_bytes(), market_raw)
    elif profile.source_kind != "synthetic":
        raise ValueError("user-declared history requires a separately supplied session calendar")
    unit = data.execution.quantity_step
    if _lot_minor(data.execution.price_tick, unit) < 1:
        raise ValueError("profile tick per lot must be representable in integer minor units")
    config = config or replace(Config(), fee_fixed=profile.fixed_fee, fee_bps="0")
    cash = _minor(config.initial_cash)
    report = market_report(data, config, strategy)
    result = report["result"]
    by_day = {row["date"]: row for row in result["fills"]}
    if len(by_day) != len(result["fills"]):
        raise ValueError("multiple fills per session are unsupported by this bridge")
    orders = {row["date"]: row for row in result["orders"]}
    if len(orders) != len(result["orders"]):
        raise ValueError("multiple orders per session are unsupported by this bridge")

    rows = csv.DictReader(io.StringIO(history_raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(rows.fieldnames or ()) != HISTORY_FIELDS:
        raise ValueError("invalid original history header")
    availability = {row["date"]: row["available_at"] for row in rows}
    ledger = PaperLedger(profile.currency, cash)
    groups, hashes, days = [], [], []
    for idx, (bar, curve) in enumerate(zip(data.snapshot.bars, result["curve"], strict=True)):
        day = str(bar.day)
        open_at, close_at = data.sessions[idx]
        group = [{"id": f"{day}:advance", "action": "advance"}]
        fill = by_day.get(day)
        order = orders.get(day)
        known_at = None
        if order:
            known_at = availability[order["signal_date"]]
            if not _utc(known_at) < _utc(open_at):
                raise ValueError("historical signal unavailable before its execution open")
            if idx == 0 or order["signal_date"] != str(data.snapshot.bars[idx - 1].day):
                raise ValueError("signal must come from the previous completed session")
        if fill:
            if not order or order["signal_date"] != fill["signal_date"]:
                raise ValueError("fill does not match causal order")
            price = _lot_minor(fill["price"], unit)
            qty, fee = fill["execution_units"], _minor(fill["fee"])
            if _minor(fill["gross"]) != price * qty:
                raise ValueError("execution cannot be represented exactly in paper lots")
            order_id = f"{day}:simulated-fill"
            group.extend(
                [
                    {
                        "id": f"{day}:submit",
                        "action": "submit",
                        "order_id": order_id,
                        "order": {
                            "symbol": profile.instrument,
                            "side": fill["side"],
                            "lots": qty,
                            "limit": price,
                            "fee": fee,
                        },
                    },
                    {
                        "id": f"{day}:fill",
                        "action": "fill",
                        "order_id": order_id,
                        "price": price,
                        "cash_delay": profile.cash_release_sessions if fill["side"] == "sell" else 0,
                    },
                ]
            )
        # Independent arithmetic and state replay through the paper journal's own ledger,
        # not a copy of the market engine's cash/position implementation.
        for event in group:
            _apply(ledger, event)
        if (
            ledger.holdings(profile.instrument) != curve["position_units"]
            or ledger.available != _minor(curve["available_cash"])
            or ledger.unsettled != _minor(curve["unsettled_cash"])
            or ledger.available + ledger.unsettled != _minor(curve["cash"])
            or ledger.equity({profile.instrument: _lot_minor(curve["close"], unit)}) != _minor(curve["equity"])
            or ledger.frozen
        ):
            raise ValueError(f"paper ledger does not reconcile market engine at {day}")
        groups.append(group)
        hashes.append(_digest(_state(ledger)))
        days.append(
            {
                "date": day,
                "opening_at": open_at,
                "signal_available_at": known_at,
                "history_available_at": availability[day],
                "declared_lag_seconds": int((_utc(availability[day]) - _utc(close_at)).total_seconds()),
                "orders": int(order is not None),
                "fills": int(fill is not None),
                "order_reason": order["reason"] if order else None,
                "equity_minor": _minor(curve["equity"]),
                "available_cash_minor": ledger.available,
                "unsettled_cash_minor": ledger.unsettled,
                "position_units": curve["position_units"],
                "risk_stopped": curve["risk_stopped"],
            }
        )
    if sum(map(len, groups)) > MAX_EVENTS:
        raise ValueError("complete history plan exceeds paper journal event limit")
    identity = {
        "schema": HISTORY_PAPER_SCHEMA,
        "engine_contract": ENGINE_CONTRACT_VERSION,
        "history_snapshot": folder.name,
        "history": manifest,
        "calendar_sha256": calendar_sha,
        "strategy": asdict(strategy),
        "config": asdict(config),
        "market_run_sha256": digest(encoded(report)),
        "plan_sha256": _digest(groups),
        "state_hashes_sha256": _digest(hashes),
        "price_basis": profile.price_basis,
        "source_kind": profile.source_kind,
    }
    return HistoryPlan(identity, _digest(identity), groups, hashes, days, report, data.snapshot.bars)


def run_history(
    folder: Path,
    db: Path,
    *,
    calendar: Path | None = None,
    config: Config | None = None,
    strategy: Strategy = DEFAULT_STRATEGY,
    max_sessions: int = 128,
    create: bool = False,
    continuous: bool = False,
    create_only: bool = False,
) -> dict:
    folder, db = Path(folder), Path(db)
    if db.resolve().is_relative_to(folder.resolve()) or (calendar and db.resolve() == Path(calendar).resolve()):
        raise ValueError("journal must not write inside the history snapshot or calendar input")
    if type(max_sessions) is not int or not 0 <= max_sessions <= 256:
        raise ValueError("max sessions must be 0..256")
    if type(create) is not bool or type(create_only) is not bool or (create and create_only):
        raise ValueError("choose a single explicit history creation mode")
    if max_sessions == 0 and (create or create_only):
        raise ValueError("verification cannot create an account")
    if db.is_symlink():
        raise ValueError("history journal must not be a symlink")
    if create_only and db.exists():
        raise ValueError("history account already exists; choose resume or a new alias")
    plan = prepare_history(folder, calendar=calendar, config=config, strategy=strategy)
    binding = plan.binding
    series = None
    if continuous:
        manifest = plan.identity["history"]
        raw = (folder / "history.csv").read_bytes()
        if digest(raw) != manifest["history_sha256"]:
            raise ValueError("history changed after planning")
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True))[1:]
        binding = _digest(
            {
                "schema": "evoquant.continuous-paper/1",
                "profile": manifest["profile_sha256"],
                "engine": plan.identity["engine_contract"],
                "strategy": plan.identity["strategy"],
                "config": plan.identity["config"],
            }
        )
        series = (binding, rows, manifest["as_of"])
    # Strict creation uses PaperJournal's exclusive file creation even if another
    # window created the account while this process was preparing its plan.
    if create_only or not db.exists():
        if not (create or create_only):
            raise ValueError("history account does not exist; use --create explicitly")
        journal = PaperJournal.create(
            db,
            currency=plan.market_run["profile"]["currency"],
            cash=_minor(plan.identity["config"]["initial_cash"]),
            kind="continuous" if continuous else "history",
            binding=binding,
        )
    else:
        journal = PaperJournal(db)
    progress = journal.advance_history(plan.identity, plan.groups, plan.state_hashes, max_sessions, series=series)
    completed = progress["completed_sessions"]
    past = plan.days[:completed]
    return {
        "status": "COMPLETE_RECONCILED_SIMULATION"
        if completed == len(plan.groups)
        else "PARTIAL_RECONCILED_SIMULATION",
        "binding": binding,
        "identity": plan.identity,
        **progress,
        "last_session": past[-1] if past else None,
        "observed_quality": (
            {
                **daily_quality(plan.bars[:completed], plan.market_run["profile"]["market"]),
                "max_declared_lag_seconds": max(d["declared_lag_seconds"] for d in past),
            }
            if past
            else None
        ),
        "reconciled_sessions": completed,
        "orders": sum(x["orders"] for x in past),
        "fills": sum(x["fills"] for x in past),
        "final_metrics": plan.market_run["result"]["metrics"] if completed == len(plan.groups) else None,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Offline simulation; timestamps and profile are declared by the source, not proof of historical "
        "data vintage or market profitability. No external orders.",
    }
