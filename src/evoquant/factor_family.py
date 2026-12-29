"""Predeclared families of bounded expression strategies.

Catalogs describe candidates, not arbitrary scripts. Selection considers
training-only local parameter plateaus, never the current holdout.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from decimal import Decimal

from . import ENGINE_CONTRACT_VERSION
from .report import digest, encoded
from .robustness import plateau
from .strategy_dsl import ExpressionStrategy

CATALOG_SCHEMA = "evoquant.factor-catalog/1"
FAMILY_SCHEMA = "evoquant.factor-family-study/1"
MAX_FAMILIES = 4
MAX_TOTAL_CANDIDATES = 16


@dataclass(frozen=True)
class Family:
    name: str
    grid: dict
    variants: tuple[ExpressionStrategy, ...]


def default_catalog() -> dict:
    """Three distinct technical hypotheses with predeclared parameter neighbourhoods."""
    from .strategy_research import GRID_SCHEMA

    return {
        "schema": CATALOG_SCHEMA,
        "families": [
            {
                "name": name,
                "grid": {"schema": GRID_SCHEMA, "expression": expr, "parameters": params},
            }
            for name, expr, params in (
                ("momentum_confirmation", "close > sma(p_period) and momentum(5) > 0", {"p_period": [5, 10, 20]}),
                ("rsi_filter", "close > sma(p_period) and rsi(5) < 80", {"p_period": [5, 10, 20]}),
                ("volatility_filter", "close > ema(p_period) and volatility(5) < 0.02", {"p_period": [5, 10, 20]}),
            )
        ],
    }


def catalog_candidates(catalog: dict) -> tuple[dict, tuple[Family, ...]]:
    from .strategy_research import candidates

    if type(catalog) is not dict or set(catalog) != {"schema", "families"} or catalog["schema"] != CATALOG_SCHEMA:
        raise ValueError("invalid factor catalog schema")
    entries = catalog["families"]
    if type(entries) is not list or not 2 <= len(entries) <= MAX_FAMILIES:
        raise ValueError("factor catalog requires 2..4 declared families")
    names = set()
    bound = set()
    groups = []
    for entry in entries:
        if type(entry) is not dict or set(entry) != {"name", "grid"}:
            raise ValueError("invalid factor family entry")
        name = entry["name"]
        if type(name) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name) or name in names:
            raise ValueError("family names must be distinct bounded ASCII identifiers")
        names.add(name)
        grid, variants = candidates(entry["grid"])
        if any(1 < len(values) < 3 for values in grid["parameters"].values()):
            raise ValueError("each varying family axis needs at least three neighbours including center")
        for strategy in variants:
            identity = strategy.compiled().identity
            if identity in bound:
                raise ValueError("duplicate bound expression across factor families")
            bound.add(identity)
        if len(bound) > MAX_TOTAL_CANDIDATES:
            raise ValueError("catalog exceeds aggregate 16-candidate limit")
        groups.append(Family(name, grid, variants))
    groups.sort(key=lambda g: g.name)
    normalized = {"schema": CATALOG_SCHEMA, "families": [{"name": g.name, "grid": g.grid} for g in groups]}
    return normalized, tuple(groups)


def select_family(groups: tuple[Family, ...], trials: list[dict]) -> tuple[int | None, list[dict]]:
    """One global training-only competition; evaluate no family holdout here."""
    offset = 0
    reports = []
    eligible = []
    for group in groups:
        size = len(group.variants)
        local = trials[offset : offset + size]
        if len(local) != size or any(
            t["candidate"] != v.compiled().identity for t, v in zip(local, group.variants, strict=True)
        ):
            raise ValueError("training trial identities do not match frozen family")
        chosen, records = plateau(group.grid, group.variants, local)
        reports.append(
            {
                "family": group.name,
                "candidate_count": size,
                "plateau": records,
                "training_winner": None if chosen is None else records[chosen]["candidate"],
            }
        )
        if chosen is not None:
            record = records[chosen]
            eligible.append(
                (
                    -Decimal(record["worst_local_return"]),
                    Decimal(record["local_return_spread"]),
                    Decimal(local[chosen]["base"]["max_drawdown"]),
                    record["candidate"],
                    offset + chosen,
                )
            )
        offset += size
    if offset != len(trials):
        raise ValueError("unexpected extra family trials")
    return (min(eligible)[-1] if eligible else None), reports


def training_scope(train, config, market, catalog, source):
    """Hash training content only; never bind future bar or holdout identity."""
    return digest(
        encoded(
            {
                "schema": "evoquant.factor-training-scope/1",
                "engine_version": ENGINE_CONTRACT_VERSION,
                "source": source,
                "catalog": catalog,
                "config": asdict(config),
                "bars": [[str(b.day), str(b.open), str(b.close), b.volume, b.tradable] for b in train.bars],
                "market_profile": asdict(market.profile) if market else None,
                "market_sessions": list(market.sessions[: len(train.bars)]) if market else None,
                "market_session_limits": [
                    [
                        s.buy_allowed,
                        s.sell_allowed,
                        None if s.lower_price is None else str(s.lower_price),
                        None if s.upper_price is None else str(s.upper_price),
                    ]
                    for s in market.execution.sessions[: len(train.bars)]
                ]
                if market
                else None,
            }
        )
    )


def training_evidence(scope, trials, family_records, selected):
    """A stable local receipt for future optional CGK learning (not a CGK vote)."""
    return digest(
        encoded(
            {
                "schema": "evoquant.factor-training-evidence/1",
                "scope": scope,
                "trials": trials,
                "selection": family_records,
                "selected_candidate": selected,
            }
        )
    )
