"""Frozen external episode validation with conditional exact sign tests.

Chronological folds and financial observations are not automatically
independent. Only externally declared independent episodes can receive
conditional p-values; all ordinary reports remain descriptive.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from math import comb
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot, parse
from .engine import Config, Strategy, run
from .market import MarketData, MarketProfile, MarketProfileV2, parse_market
from .report import digest, encoded
from .strategy_dsl import ExpressionStrategy
from .strategy_research import MAX_FACTOR_WORK, MAX_WORK, _factor_work, read_object
from .walkforward import stress_config

MANIFEST_SCHEMA = "evoquant.external-validation-input/1"
REPORT_SCHEMA = "evoquant.external-validation/1"
MIN_UNITS = 12
MAX_UNITS = 64
MAX_HYPOTHESES = 8
MAX_INPUT_BYTES = 64 * 1024 * 1024
ALPHA = Fraction(1, 20)
PRIMARY_TEST = "one-sided sign test of double-cost episode net-return excess versus trend20; ties excluded"
MULTIPLICITY = "Holm FWER, all declared hypotheses retained; unavailable tests count as p=1 for adjustment"


def validation_protocol() -> dict:
    """Fixed method declaration; no outcome access."""
    return {
        "report_schema": REPORT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "primary_test": PRIMARY_TEST,
        "multiplicity": MULTIPLICITY,
        "alpha": {"numerator": ALPHA.numerator, "denominator": ALPHA.denominator},
        "baseline": {"kind": "trend", "lookback": 20},
        "cost_regimes": {"base": "descriptive", "double_cost": "primary"},
        "cost_multiplier": 2,
        "episode_start": "cash_with_independent_warmup_after_declared_training_cutoff",
        "minimum_non_tied_units": MIN_UNITS,
        "conditional_tests_require": "declared_independent_mode_basis_at_least_20_characters_nonoverlapping_dates_and_minimum_units",
        "unavailable_tests": "retained_in_Holm_denominator",
        "independence_verified": False,
    }


@dataclass(frozen=True)
class PreparedValidation:
    manifest: dict
    config: Config
    strategies: dict[str, ExpressionStrategy]
    data: dict[str, tuple[Snapshot, MarketData | None, str]]
    cutoff_text: str
    declared: dict
    overlapping: bool
    independent: bool


def sign_pvalue(wins: int, losses: int) -> Fraction | None:
    """One-sided exact binomial tail under independent fair signs; ties omitted."""
    if type(wins) is not int or type(losses) is not int or min(wins, losses) < 0 or wins + losses > MAX_UNITS:
        raise ValueError("invalid bounded sign counts")
    n = wins + losses
    if n < MIN_UNITS:
        return None
    return Fraction(sum(comb(n, k) for k in range(wins, n + 1)), 2**n)


def holm_adjust(pvalues: dict[str, Fraction | None]) -> dict[str, Fraction | None]:
    """Holm FWER adjustment; unavailable tests stay in the declared denominator."""
    if not 1 <= len(pvalues) <= MAX_HYPOTHESES or any(p is not None and not 0 <= p <= 1 for p in pvalues.values()):
        raise ValueError("invalid predeclared hypothesis family")
    ordered = sorted(pvalues, key=lambda k: (pvalues[k] if pvalues[k] is not None else Fraction(1), k))
    running = Fraction(0)
    adjusted = {}
    for i, key in enumerate(ordered):
        p = pvalues[key]
        running = max(running, min(Fraction(1), (len(ordered) - i) * (p if p is not None else Fraction(1))))
        adjusted[key] = None if p is None else running
    return adjusted


def _identifier(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("invalid external validation identifier")
    return value


def _contained(root: Path, value: str, expected_hash: str, limit: int) -> Path:
    if type(value) is not str:
        raise ValueError("expected local relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("external validation paths must be local relative paths")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("symlink external validation inputs refused")
    if not current.is_file() or current.stat().st_size > limit or not current.resolve().is_relative_to(root):
        raise ValueError("invalid bounded external validation file")
    with current.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or digest(raw) != expected_hash:
        raise ValueError("external validation input digest mismatch")
    return current


def _fraction(value):
    return None if value is None else {"numerator": value.numerator, "denominator": value.denominator}


def _verified_bytes(path: Path, expected_hash: str, limit: int) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or digest(raw) != expected_hash:
        raise ValueError("external validation input changed while reading")
    return raw


def _profile_from_verified_bytes(raw: bytes) -> MarketProfile:
    # Parse the same bytes whose digest is checked. Preserve existing profile
    # field and schema rules rather than reopening an unbound pathname.
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise TypeError("expected profile object")
    cls = MarketProfileV2 if obj.get("schema") == "evoquant.market-profile/2" else MarketProfile
    if set(obj) != set(cls.__dataclass_fields__):
        raise ValueError("expected all declared profile fields; implicit rules are not supported")
    profile = cls(**obj)
    profile.values()
    return profile


def _conditions(config: Config, snapshot: Snapshot, market: MarketData | None):
    c = config
    policy = market.execution if market else None
    if market:
        if config.fee_fixed != Config().fee_fixed or config.fee_bps != Config().fee_bps:
            raise ValueError("market profiles supply their fees")
        c = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
    stress = stress_config(c)
    stress_policy = (
        replace(policy, buy_fee_bps=policy.buy_fee_bps * 2, sell_fee_bps=policy.sell_fee_bps * 2) if policy else None
    )
    if stress_policy:
        stress_policy.validate(len(snapshot.bars))
    return c, policy, stress, stress_policy


def prepare_validation(manifest_path: Path) -> PreparedValidation:
    """Validate all bound local inputs and method assumptions, before any outcomes."""
    manifest = read_object(manifest_path)
    if (
        set(manifest) != {"schema", "independence", "training_cutoff", "hypotheses", "episodes", "config"}
        or manifest["schema"] != MANIFEST_SCHEMA
    ):
        raise ValueError("invalid external validation manifest")
    cutoff_text = manifest["training_cutoff"]
    if type(cutoff_text) is not str:
        raise ValueError("training cutoff must be an ISO date")
    cutoff = date.fromisoformat(cutoff_text)
    if cutoff.isoformat() != cutoff_text:
        raise ValueError("training cutoff must be an ISO date")
    declared = manifest["independence"]
    if (
        type(declared) is not dict
        or set(declared) != {"mode", "basis"}
        or declared["mode"] not in {"descriptive", "declared_independent"}
    ):
        raise ValueError("independence mode must be explicit")
    basis = declared["basis"]
    if type(basis) is not str or not 1 <= len(basis) <= 512 or basis.strip() != basis:
        raise ValueError("independence basis must be a bounded explicit declaration")
    config_data = manifest["config"]
    if type(config_data) is not dict or set(config_data) != set(Config.__dataclass_fields__):
        raise ValueError("config must explicitly freeze all engine parameters")
    config = Config(**config_data)
    config.values()
    hypotheses = manifest["hypotheses"]
    if type(hypotheses) is not list or not 1 <= len(hypotheses) <= MAX_HYPOTHESES:
        raise ValueError("declare 1..8 fixed distinct hypotheses")
    strategies = {}
    identities = set()
    for entry in hypotheses:
        if type(entry) is not dict or set(entry) != {"id", "spec"}:
            raise ValueError("invalid hypothesis entry")
        name = _identifier(entry["id"])
        strategy = ExpressionStrategy.from_spec(entry["spec"])
        key = strategy.compiled().identity
        if name in strategies or key in identities:
            raise ValueError("duplicate fixed hypothesis")
        identities.add(key)
        strategies[name] = strategy
    strategies = dict(sorted(strategies.items()))
    episodes = manifest["episodes"]
    if type(episodes) is not list or not 2 <= len(episodes) <= MAX_UNITS:
        raise ValueError("declare 2..64 fixed external episodes")
    root = manifest_path.resolve().parent
    data = {}
    hashes = set()
    fingerprints = set()
    ranges = []
    warmup = max(max(s.compiled().warmup for s in strategies.values()), 20)
    total = 0
    input_bytes = 0
    for entry in episodes:
        if type(entry) is not dict or set(entry) not in (
            {"id", "csv", "sha256"},
            {"id", "csv", "sha256", "profile", "profile_sha256"},
        ):
            raise ValueError("invalid external episode")
        name = _identifier(entry["id"])
        csv = _contained(root, entry["csv"], entry["sha256"], 32 * 1024 * 1024)
        raw = _verified_bytes(csv, entry["sha256"], 32 * 1024 * 1024)
        input_bytes += len(raw)
        market = None
        if "profile" in entry:
            profile = _contained(root, entry["profile"], entry["profile_sha256"], 64 * 1024)
            profile_raw = _verified_bytes(profile, entry["profile_sha256"], 64 * 1024)
            input_bytes += len(profile_raw)
            market = parse_market(raw, _profile_from_verified_bytes(profile_raw))
            snapshot = market.snapshot
        else:
            snapshot = parse(raw)
        if input_bytes > MAX_INPUT_BYTES:
            raise ValueError("external validation exceeds aggregate input size limit")
        if digest(snapshot.raw) != entry["sha256"]:
            raise ValueError("episode changed while reading")
        if snapshot.bars[0].day <= cutoff:
            raise ValueError("external episode must start after declared training cutoff")
        if not warmup + 2 <= len(snapshot.bars) <= 2000:
            raise ValueError("each external episode needs full warmup + two sessions and at most 2000 sessions")
        fingerprint = digest(
            encoded([[str(b.open.normalize()), str(b.close.normalize()), b.volume, b.tradable] for b in snapshot.bars])
        )
        if name in data or entry["sha256"] in hashes or fingerprint in fingerprints:
            raise ValueError("duplicate episode identity or same path relabeled")
        total += len(snapshot.bars)
        if (
            2 * total * (len(strategies) + 1) > MAX_WORK
            or 2 * total * sum(_factor_work(v) for v in strategies.values()) > MAX_FACTOR_WORK
        ):
            raise ValueError("external validation exceeds bounded work budget")
        hashes.add(entry["sha256"])
        fingerprints.add(fingerprint)
        ranges.append((snapshot.bars[0].day, snapshot.bars[-1].day))
        _conditions(config, snapshot, market)
        data[name] = (snapshot, market, fingerprint)
    # This is deliberately conservative; separated dates still DO NOT establish independence.
    ordered = sorted(ranges)
    overlapping = any(a[1] >= b[0] for a, b in pairwise(ordered))
    independent = (
        declared["mode"] == "declared_independent" and len(basis) >= 20 and not overlapping and len(data) >= MIN_UNITS
    )
    return PreparedValidation(manifest, config, strategies, data, cutoff_text, declared, overlapping, independent)


def validation_report_prepared(prepared: PreparedValidation) -> dict:
    # Outcome phase: pass only an internally prepared object, not user-supplied
    # deserialized state.
    manifest, config, strategies = prepared.manifest, prepared.config, prepared.strategies
    cutoff_text, declared, overlapping, independent = (
        prepared.cutoff_text,
        prepared.declared,
        prepared.overlapping,
        prepared.independent,
    )
    results = []
    for name, (snapshot, market, fingerprint) in sorted(prepared.data.items()):
        c, policy, stress, stress_policy = _conditions(config, snapshot, market)
        outcomes = {}
        for regime, cfg, execution in (("base", c, policy), ("double_cost", stress, stress_policy)):
            baseline = run(snapshot, cfg, Strategy("trend", 20), execution=execution)["metrics"]
            candidates = {}
            for key, strategy in strategies.items():
                m = run(snapshot, cfg, strategy, execution=execution)["metrics"]
                candidates[key] = {
                    "metrics": m,
                    "net_return_excess_vs_trend20": str(Decimal(m["net_return"]) - Decimal(baseline["net_return"])),
                }
            outcomes[regime] = {"trend20": baseline, "hypotheses": candidates}
        results.append(
            {
                "episode": name,
                "data_sha256": digest(snapshot.raw),
                "snapshot_sha256": snapshot.sha256,
                "path_fingerprint": fingerprint,
                "first": str(snapshot.bars[0].day),
                "last": str(snapshot.bars[-1].day),
                "sessions": len(snapshot.bars),
                "market_profile_sha256": market.profile_sha256 if market else None,
                "outcomes": outcomes,
            }
        )
    # Double cost is the single primary regime, predeclared by this schema. Base is descriptive.
    raw_p = {}
    summaries = {}
    for key in strategies:
        rows = [r["outcomes"]["double_cost"]["hypotheses"][key] for r in results]
        delta = [Decimal(r["net_return_excess_vs_trend20"]) for r in rows]
        wins, losses = sum(d > 0 for d in delta), sum(d < 0 for d in delta)
        raw_p[key] = sign_pvalue(wins, losses) if independent else None
        summaries[key] = {
            "wins": wins,
            "losses": losses,
            "ties": len(delta) - wins - losses,
            "risk_stopped_episodes": sum(r["metrics"]["risk_stopped"] for r in rows),
            "no_fill_episodes": sum(r["metrics"]["fills"] == 0 for r in rows),
            "minimum_excess": str(min(delta)),
            "maximum_excess": str(max(delta)),
            "conditional_sign_p": _fraction(raw_p[key]),
        }
    adjusted = holm_adjust(raw_p)
    for key, row in summaries.items():
        row["conditional_holm_p"] = _fraction(adjusted[key])
        row["conditional_rejection_at_0_05"] = None if adjusted[key] is None else adjusted[key] <= ALPHA
    return {
        "schema": REPORT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(manifest)),
        "independence_declaration": declared,
        "training_cutoff_declared": cutoff_text,
        "independence_verified": False,
        "date_ranges_overlap": overlapping,
        "statistical_status": "conditional_on_external_independence" if independent else "descriptive_only",
        "primary_test": PRIMARY_TEST,
        "multiplicity": MULTIPLICITY,
        "hypotheses": {
            k: {"bound_expression_sha256": v.compiled().identity, "spec": v.spec()} for k, v in strategies.items()
        },
        "episodes": results,
        "summary": summaries,
        "model_calls": 0,
        "automatic_deployment": False,
        "warning": "File hashes and nonoverlapping dates cannot certify independence or prior registration. Conditional p-values require the externally declared sampling assumption; no claim of market profitability or deployment.",
    }


def validation_report(manifest_path: Path) -> dict:
    return validation_report_prepared(prepare_validation(manifest_path))


def verify_validation(manifest_path: Path, report: dict) -> bool:
    return encoded(validation_report(manifest_path)) == encoded(report)


def write_demo(root: Path) -> Path:
    """Small clearly artificial descriptive fixture; never claims independence."""
    from datetime import timedelta

    from .data import FIELDS
    from .strategy_dsl import SCHEMA

    root.mkdir(parents=True, exist_ok=False)
    episodes = []
    for j in range(3):
        rows = [",".join(FIELDS)]
        price = Decimal(100 + j * 7)
        for i in range(45):
            day = date(2020, 1, 1) + timedelta(days=j * 60 + i)
            closing = price + Decimal((i % 5 - 1) * (j + 1)) / 10
            rows.append(f"{day},{price},{closing},100000,1")
            price = closing
        path = root / f"demo-{j}.csv"
        raw = ("\n".join(rows) + "\n").encode()
        path.write_bytes(raw)
        episodes.append({"id": f"demo_{j}", "csv": path.name, "sha256": digest(raw)})
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "training_cutoff": "2019-12-31",
        "independence": {
            "mode": "descriptive",
            "basis": "Artificial deterministic exercise, not independent market evidence.",
        },
        "hypotheses": [
            {"id": "fast_trend", "spec": {"schema": SCHEMA, "expression": "close > sma(5)", "parameters": {}}},
            {
                "id": "momentum_filter",
                "spec": {"schema": SCHEMA, "expression": "close > ema(10) and momentum(5) > 0", "parameters": {}},
            },
        ],
        "episodes": episodes,
        "config": asdict(Config()),
    }
    path = root / "manifest.json"
    path.write_bytes(encoded(manifest))
    return path
