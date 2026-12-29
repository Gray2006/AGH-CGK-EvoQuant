"""Market-labelled, versioned offline execution inputs.

Profiles declare simulation assumptions. They are NOT certified exchange rules.
The shared engine consumes per-session limits and integer counts of asset lots.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import Bar, Snapshot, number, synthetic
from .engine import Config, ExecutionPolicy, SessionLimits, Strategy, run
from .report import digest, encoded

MARKETS = {"CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"}
DEFAULT_STRATEGY = Strategy()
FIELDS = (
    "market",
    "instrument",
    "currency",
    "date",
    "open_at",
    "close_at",
    "open",
    "close",
    "volume",
    "tradable",
    "buy_allowed",
    "sell_allowed",
    "band_state",
    "lower_price",
    "upper_price",
)


def _day(value: str) -> date:
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("noncanonical date")
    return result


def _utc(value: str) -> datetime:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("timestamp must be canonical UTC YYYY-MM-DDTHH:MM:SSZ")
    return datetime.fromisoformat(value)


def _flag(value: str) -> bool:
    if value not in {"0", "1"}:
        raise ValueError("execution state must be explicitly 0 or 1")
    return value == "1"


@dataclass(frozen=True)
class MarketProfile:
    market: str
    instrument: str
    currency: str
    profile_id: str
    source_kind: str
    data_source: str
    rule_source: str
    effective_from: str
    effective_to: str
    quantity_step: str
    price_tick: str
    min_order_value: str
    fixed_fee: str
    buy_fee_bps: str
    sell_fee_bps: str
    cash_release_sessions: int
    annual_sessions: int
    price_basis: str = "unadjusted_no_events"
    schema: str = "evoquant.market-profile/1"

    def values(self) -> dict[str, Decimal]:
        if self.schema not in {"evoquant.market-profile/1", "evoquant.market-profile/2"} or self.market not in MARKETS:
            raise ValueError("unsupported market or profile schema")
        if (self.schema.endswith("/2")) != isinstance(self, MarketProfileV2):
            raise ValueError("market profile schema and fields mismatch")
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", self.instrument):
            raise ValueError("invalid instrument identity")
        if not re.fullmatch(r"[A-Z][A-Z0-9]{2,9}", self.currency):
            raise ValueError("invalid quote currency")
        for value in (self.profile_id, self.data_source, self.rule_source):
            if type(value) is not str or not value.strip() or len(value) > 256:
                raise ValueError("profile data and rule provenance must be declared")
        if self.price_basis != "unadjusted_no_events":
            raise ValueError("corporate actions or adjusted-price inputs are unsupported")
        if self.source_kind not in {"synthetic", "user_declared"}:
            raise ValueError("profile source_kind must explicitly identify simulation assumptions")
        if _day(self.effective_from) > _day(self.effective_to):
            raise ValueError("inverted profile effective dates")
        vals = {
            k: number(getattr(self, k), name=k)
            for k in ("quantity_step", "price_tick", "min_order_value", "fixed_fee", "buy_fee_bps", "sell_fee_bps")
        }
        cfg = Config(fee_fixed=self.fixed_fee, fee_bps="0")
        cfg.values()
        # Validate policy fields here; individual session constraints are checked on load.
        ExecutionPolicy(
            vals["quantity_step"],
            vals["price_tick"],
            vals["min_order_value"],
            vals["buy_fee_bps"],
            vals["sell_fee_bps"],
            self.cash_release_sessions,
            self.annual_sessions,
            (),
        ).validate(0)
        return vals


@dataclass(frozen=True, kw_only=True)
class MarketProfileV2(MarketProfile):
    """Minimum order size and increment are distinct; v1 remains byte-compatible."""

    min_buy_quantity: str
    min_sell_quantity: str
    max_order_quantity: str | None
    allow_full_exit_below_minimum: bool
    schema: str = "evoquant.market-profile/2"

    def quantity_limits(self, values: dict[str, Decimal]) -> dict:
        step = values["quantity_step"]

        def units(value: str, name: str) -> int:
            q = number(value, name=name)
            if q <= 0 or q % step:
                raise ValueError("order quantity must be a positive multiple of quantity step")
            return int(q / step)

        lo_buy = units(self.min_buy_quantity, "min_buy_quantity")
        lo_sell = units(self.min_sell_quantity, "min_sell_quantity")
        hi = units(self.max_order_quantity, "max_order_quantity") if self.max_order_quantity is not None else None
        if hi is not None and hi < max(lo_buy, lo_sell):
            raise ValueError("maximum order quantity below minimum")
        if type(self.allow_full_exit_below_minimum) is not bool:
            raise ValueError("full exit rule must be explicitly true or false")
        return {
            "min_buy_units": lo_buy,
            "min_sell_units": lo_sell,
            "max_order_units": hi,
            "allow_full_exit_below_minimum": self.allow_full_exit_below_minimum,
        }

    def values(self) -> dict[str, Decimal]:
        result = super().values()
        self.quantity_limits(result)
        return result


@dataclass(frozen=True)
class MarketData:
    profile: MarketProfile
    snapshot: Snapshot
    execution: ExecutionPolicy
    data_sha256: str
    profile_sha256: str
    sessions: tuple[tuple[str, str], ...]


def load_profile(path: Path) -> MarketProfile:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 64 * 1024:
        raise ValueError("profile must be regular local JSON <=64 KiB")
    obj = json.loads(path.read_bytes())
    if not isinstance(obj, dict):
        raise TypeError("expected profile object")
    profile_type = MarketProfileV2 if obj.get("schema") == "evoquant.market-profile/2" else MarketProfile
    if set(obj) != set(profile_type.__dataclass_fields__):
        raise ValueError("expected all declared profile fields; implicit rules are not supported")
    profile = profile_type(**obj)
    profile.values()
    return profile


def parse_market(raw: bytes, profile: MarketProfile) -> MarketData:
    vals = profile.values()
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError("market CSV exceeds 32 MiB")
    tick, unit = vals["price_tick"], vals["quantity_step"]
    bounds = (_day(profile.effective_from), _day(profile.effective_to))
    bars, limits, timestamps = [], [], []
    previous_end = None
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("incorrect market snapshot schema")
        with localcontext() as ctx:
            ctx.prec = 40
            for line, row in enumerate(reader, 2):
                if None in row or any(v is None for v in row.values()):
                    raise ValueError(f"line {line}: missing/extra field")
                if (row["market"], row["instrument"], row["currency"]) != (
                    profile.market,
                    profile.instrument,
                    profile.currency,
                ):
                    raise ValueError(f"line {line}: market, instrument or currency mismatch")
                day = _day(row["date"])
                if not bounds[0] <= day <= bounds[1] or (bars and bars[-1].day >= day):
                    raise ValueError(f"line {line}: outside effective profile or unordered session")
                start, end = _utc(row["open_at"]), _utc(row["close_at"])
                if not start < end or (previous_end is not None and start <= previous_end):
                    raise ValueError(f"line {line}: opening must strictly follow prior observed close")
                if abs((start.date() - day).days) > 1 or end - start > timedelta(days=1):
                    raise ValueError(f"line {line}: session timestamp/date mismatch")
                opening, closing = (number(row[k], name=k) for k in ("open", "close"))
                if not all(p > 0 and p % tick == 0 for p in (opening, closing)):
                    raise ValueError(f"line {line}: nonpositive or off-tick quote")
                volume = number(row["volume"], name="volume")
                count = int((volume / unit).to_integral_value(rounding=ROUND_FLOOR))
                if count > 10**15:
                    raise ValueError("normalized execution volume too large")
                tradable, buy, sell = (_flag(row[k]) for k in ("tradable", "buy_allowed", "sell_allowed"))
                if tradable and volume <= 0:
                    raise ValueError("tradable session requires positive volume")
                if not tradable and (
                    volume or buy or sell or opening != closing or (bars and closing != bars[-1].close)
                ):
                    raise ValueError("halted session must have zero volume, no sides, carried close")
                low, high = (number(row[k], name=k) if row[k] else None for k in ("lower_price", "upper_price"))
                if row["band_state"] not in {"bounded", "unbounded"}:
                    raise ValueError("opening price band must be explicitly declared")
                if row["band_state"] == "bounded":
                    if low is None or high is None or not 0 < low <= opening <= high or low % tick or high % tick:
                        raise ValueError("invalid or off-tick opening price band")
                elif low is not None or high is not None:
                    raise ValueError("unbounded session must not contain price limits")
                limits.append(SessionLimits(buy, sell, low, high))
                bars.append(Bar(day, opening, closing, count, tradable))
                timestamps.append((row["open_at"], row["close_at"]))
                previous_end = end
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("invalid UTF-8 market CSV") from exc
    if not 2 <= len(bars) <= 20000:
        raise ValueError("expected 2..20000 sessions")
    profile_sha = digest(encoded(asdict(profile)))
    data_sha = digest(raw)
    # Bind the engine snapshot to asset + market + currency + rule version.
    identity = digest(encoded({"profile_sha256": profile_sha, "data_sha256": data_sha}))
    execution = ExecutionPolicy(
        unit,
        tick,
        vals["min_order_value"],
        vals["buy_fee_bps"],
        vals["sell_fee_bps"],
        profile.cash_release_sessions,
        profile.annual_sessions,
        tuple(limits),
        **(profile.quantity_limits(vals) if isinstance(profile, MarketProfileV2) else {}),
    )
    execution.validate(len(bars))
    return MarketData(
        profile, Snapshot(tuple(bars), identity, raw), execution, data_sha, profile_sha, tuple(timestamps)
    )


def load_market(path: Path, profile: MarketProfile) -> MarketData:
    with path.open("rb") as f:
        return parse_market(f.read(32 * 1024 * 1024 + 1), profile)


def market_report(data: MarketData, config: Config | None = None, strategy: Strategy = DEFAULT_STRATEGY) -> dict:
    if config is None:
        config = replace(Config(), fee_fixed=data.profile.fixed_fee, fee_bps="0")
    config.values()
    if Decimal(config.fee_fixed) != Decimal(data.profile.fixed_fee) or Decimal(config.fee_bps):
        raise ValueError("fees must come from the frozen market profile")
    result = run(data.snapshot, config, strategy, execution=data.execution)
    time_by_day = {str(b.day): pair for b, pair in zip(data.snapshot.bars, data.sessions, strict=True)}
    for rows in (result["orders"], result["fills"]):
        for row in rows:
            row["signal_known_at"] = time_by_day[row["signal_date"]][1]
            row["execution_open_at"] = time_by_day[row["date"]][0]
    return {
        "schema": "evoquant.market-run/1",
        "engine_version": ENGINE_CONTRACT_VERSION,
        "profile": asdict(data.profile),
        "profile_sha256": data.profile_sha256,
        "data_sha256": data.data_sha256,
        "identity_sha256": data.snapshot.sha256,
        "sessions": [list(x) for x in data.sessions],
        "result": result,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Declared offline simulation only; not verified exchange calendars, fees or tradability. "
        "One order per session; no intraday or corporate actions, shorting, leverage or real execution.",
    }


def verify_market(data: MarketData, report: dict) -> bool:
    if report.get("identity_sha256") != data.snapshot.sha256:
        return False
    result = report["result"]
    regenerated = market_report(data, Config(**result["config"]), Strategy(**result["strategy"]))
    return regenerated == report


def mechanism_fixtures(sessions: int = 60) -> dict[str, tuple[MarketProfile, bytes]]:
    """Four illustrative rulesets; values are not real exchange or broker schedules."""
    specs = {
        "CN_A": ("CNY", "100", 1, 252),
        "US_EQUITY": ("USD", "1", 1, 252),
        "HK_EQUITY": ("HKD", "500", 2, 252),
        "CRYPTO_SPOT": ("USDT", "0.001", 0, 365),
    }
    out = {}
    if type(sessions) is not int or not 2 <= sessions <= 240:
        raise ValueError("fixture sessions must be 2..240")
    base = synthetic().bars[:sessions]
    for market, (currency, step, lag, annual) in specs.items():
        profile = MarketProfile(
            market,
            "SYNTH-" + market,
            currency,
            "fixture-" + market + "-1",
            "synthetic",
            "built-in synthetic closing prices",
            "illustrative mechanism rules only",
            "2020-01-01",
            "2021-12-31",
            step,
            "0.01",
            "1",
            "1",
            "5",
            "8",
            lag,
            annual,
        )
        rows = [",".join(FIELDS)]
        for idx, b in enumerate(base):
            day = date(2020, 1, 1) + timedelta(days=idx) if market == "CRYPTO_SPOT" else b.day
            start = datetime.combine(day, datetime.min.time(), UTC)
            if market == "CRYPTO_SPOT":
                end = start + timedelta(hours=24, seconds=-1)  # explicit one-second fixture gap
            else:
                start += timedelta(hours=1)
                end = start + timedelta(hours=6)
            # Distinct known-at-open side restrictions during the fixture.
            buy = int(idx != 1)
            sell = int(idx != 31)
            band = f"bounded,{b.open - 5},{b.open + 5}" if market == "CN_A" else "unbounded,,"
            rows.append(
                f"{profile.market},{profile.instrument},{profile.currency},{day},"
                f"{start.strftime('%Y-%m-%dT%H:%M:%SZ')},{end.strftime('%Y-%m-%dT%H:%M:%SZ')},"
                f"{b.open},{b.close},{b.volume},1,{buy},{sell},{band}"
            )
        out[market] = (profile, ("\n".join(rows) + "\n").encode())
    return out
