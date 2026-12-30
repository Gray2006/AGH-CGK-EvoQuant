"""Generate bounded indicator mutations from training-only grammar mining."""

import re
from decimal import Decimal

from .factor_family import CATALOG_SCHEMA, catalog_candidates
from .factor_mining import default_mining_catalog, mine
from .strategy_research import GRID_SCHEMA


def offspring(study):
    """Only alter the first indicator in each parent. Do not retry the parent's window."""
    records = {r["candidate"]: r for r in study["records"]}
    families = []
    lineage = []
    for identity in study["eligible_ranking"]:
        parent = records[identity]
        if Decimal(parent["worst_training_return"]) <= 0:
            continue
        expression = parent["spec"]["expression"]
        match = re.search(r"(?:sma|rsi|momentum|volatility)\((\d+)\)", expression)
        if not match:
            continue
        center = int(match.group(1))
        step = max(1, center // 5)
        values = [center + i * step for i in (-2, -1, 1, 2, 3)]
        varied = expression[: match.start(1)] + "p_period" + expression[match.end(1) :]
        name = "parent_" + identity[:16]
        families.append(
            {"name": name, "grid": {"schema": GRID_SCHEMA, "expression": varied, "parameters": {"p_period": values}}}
        )
        lineage.append({"family": name, "parent": identity, "expression": expression, "periods": values})
        if len(families) == 3:
            break
    if len(families) < 2:
        return None, lineage
    catalog = {"schema": CATALOG_SCHEMA, "families": families}
    catalog_candidates(catalog)
    return catalog, lineage


def discover(market, config):
    study = mine(market.snapshot, default_mining_catalog(), config, source="market_profile", market=market)
    catalog, lineage = offspring(study)
    return study, catalog, lineage
