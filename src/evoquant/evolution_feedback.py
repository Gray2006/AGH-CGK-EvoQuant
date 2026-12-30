"""Independent, bounded CGK receipts for verified frozen strategy-training gates.

Only opaque training identities and aggregate fixed gate booleans enter CGK.
The strategy journal and its holdout decisions remain distinct and unchanged.
"""

from decimal import Decimal
from pathlib import Path

from .evolution_journal import MAX_GENERATIONS, _check
from .factor_gate_diagnostics import COMPONENTS, SCENARIOS, Case, DiagnosticContract, Scope, _diagnose_scopes, _hex
from .factor_mining import MAX_CANDIDATES, verify_mining
from .strategy_evolution import _segment

SCHEMA = "evoquant.evolution-training-feedback/1"
CONTRACT = DiagnosticContract(
    schema=SCHEMA,
    sample_schema="evoquant.evolution-gate-sample/1",
    goal="strategy-evolution-training-gates",
    project_prefix="evoquant:evolution-gate:",
    fact_source="verified-local-frozen-training",
    strategy_prefix="evolution-gate-v1:",
    application_id=0x45564546,
    max_cases=MAX_CANDIDATES * len(SCENARIOS) * len(COMPONENTS),
    source="verified_local_training_gate_aggregates",
)


def training_scope(snapshot, report, *, market=None):
    """Re-mine the exact bounded training slice before deriving any CGK inputs."""
    if not verify_mining(snapshot, report, market=market) or report.get("holdout_accessed") is not False:
        raise ValueError("frozen strategy-training report does not reproduce")
    scope, evidence = report["training_scope_sha256"], report["training_receipt_sha256"]
    if not _hex(scope) or not _hex(evidence):
        raise ValueError("invalid frozen training evidence identity")
    seen = set()
    cases = []
    for trial in sorted(report["records"], key=lambda t: t["candidate"]):
        candidate = trial["candidate"]
        if not _hex(candidate) or candidate in seen:
            raise ValueError("invalid or duplicate training candidate identity")
        seen.add(candidate)
        checks = []
        for scenario in SCENARIOS:
            metrics = [block[scenario] for block in trial["training_blocks"]]
            bits = (
                all(m["fills"] > 0 for m in metrics),
                all(not m["risk_stopped"] for m in metrics),
                all(Decimal(m["net_return"]) >= 0 for m in metrics),
            )
            for (component, _), passed in zip(COMPONENTS, bits, strict=True):
                checks.append(passed)
                cases.append(Case(scope, candidate, scenario, component, passed, CONTRACT))
        if all(checks) != trial["eligible"]:
            raise ValueError("aggregate components differ from frozen training eligibility")
    if not 1 <= len(cases) <= CONTRACT.max_cases:
        raise ValueError("invalid bounded training receipt count")
    return Scope(scope, evidence, tuple(cases))


def learn_frozen_training(market, journal: dict, path: Path, *, consent: bool, budget=32):
    """Called after host validates the strategy journal; never ingest evaluation rows.

    ``consent`` declares permission to derive local training-only aggregate
    receipts from this data. It does not allow sending raw market data to a model.
    A zero budget is a read-only audit of an existing dedicated feedback ledger.
    """
    if consent is not True:
        raise ValueError("explicit permission for local training-gate feedback required")
    if type(budget) is not int or not 0 <= budget <= 128:
        raise ValueError("feedback budget must be 0..128")
    train = journal["identity"]["plan"]["train"]
    if type(train) is not int or not 60 <= train <= 240:
        raise ValueError("invalid frozen training window")
    frozen = [row["frozen"] for row in journal["history"]]
    if journal["pending"] is not None:
        frozen.append(journal["pending"])
    if not 1 <= len(frozen) <= MAX_GENERATIONS:
        raise ValueError("invalid generation count")
    scopes = {}
    prior_cutoff = 0
    for record in frozen:
        _check(record)
        cutoff = record["cutoff_count"]
        if type(cutoff) is not int or not max(train, prior_cutoff + 1) <= cutoff <= len(market.snapshot.bars):
            raise ValueError("invalid chronological training cutoff")
        sample, profile = _segment(market.snapshot, market, cutoff - train, cutoff)
        scope = training_scope(sample, record["training"], market=profile)
        if scope.identity in scopes and scopes[scope.identity] != scope:
            raise ValueError("frozen training identity conflict")
        scopes[scope.identity] = scope
        prior_cutoff = cutoff
    return _diagnose_scopes(tuple(scopes.values()), path, budget=budget, contract=CONTRACT)
