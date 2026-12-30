"""Bounded autonomous champion/challenger research, never a live trading policy."""

from dataclasses import asdict, replace
from decimal import Decimal as D

from . import ENGINE_CONTRACT_VERSION
from .engine import Config, Strategy, run
from .factor_mining import default_mining_catalog, enumerate_candidates, mine
from .report import digest, encoded
from .research import subset
from .strategy_dsl import ExpressionStrategy
from .strategy_research import _identity
from .walkforward import stress_config

SCHEMA = "evoquant.strategy-evolution/1"
DEFAULT_CONFIG = Config()


def _segment(snapshot, market, start, stop):
    sample = subset(snapshot, start, stop)
    if market is None:
        return sample, None
    execution = replace(market.execution, sessions=market.execution.sessions[start:stop])
    sessions = market.sessions[start:stop]
    # Only the selected past segment contributes to the identity.
    raw_identity = digest(
        encoded(
            {
                "prices": sample.sha256,
                "profile": market.profile_sha256,
                "rules": [str(x) for x in execution.sessions],
                "times": sessions,
            }
        )
    )
    return sample, replace(market, snapshot=sample, execution=execution, sessions=sessions, data_sha256=raw_identity)


def _evaluate(segment, config, candidate):
    snapshot, market = segment
    policy = market.execution if market else None
    stressed = (
        replace(policy, buy_fee_bps=policy.buy_fee_bps * 2, sell_fee_bps=policy.sell_fee_bps * 2) if policy else None
    )

    def strategy():
        return (
            Strategy(candidate or "cash")
            if candidate is None or isinstance(candidate, str)
            else ExpressionStrategy.from_spec(candidate)
        )

    return {
        "base": run(snapshot, config, strategy(), execution=policy)["metrics"],
        "double_cost": run(snapshot, stress_config(config), strategy(), execution=stressed)["metrics"],
    }


def _eligible(metrics, controls):
    return all(
        m["fills"] > 0
        and not m["risk_stopped"]
        and D(m["net_return"]) > max(D(0), D(controls["trend"][k]["net_return"]))
        and D(m["max_drawdown"]) <= D(controls["hold"][k]["max_drawdown"])
        for k, m in metrics.items()
    )


def _improves(challenger, incumbent):
    return all(
        D(challenger[k]["net_return"]) > D(incumbent[k]["net_return"])
        and D(challenger[k]["max_drawdown"]) <= D(incumbent[k]["max_drawdown"])
        for k in challenger
    )


def compare(evaluation, config, incumbent, selected):
    old = _evaluate(evaluation, config, incumbent)
    challenger = _evaluate(evaluation, config, selected) if selected != incumbent else old
    controls = {name: _evaluate(evaluation, config, name) for name in ("cash", "trend", "hold")}
    old_ok = incumbent is not None and _eligible(old, controls)
    better = (
        selected is not None
        and selected != incumbent
        and _eligible(challenger, controls)
        and (_improves(challenger, old) if old_ok else True)
    )
    after = selected if better else incumbent if old_ok else None
    decision = "adopt_research_challenger" if better else "retain_research_incumbent" if old_ok else "rollback_to_cash"
    return {
        "incumbent_metrics": old,
        "challenger_metrics": challenger,
        "evaluation_controls": controls,
        "decision": decision,
        "incumbent_after": after,
    }


def next_catalog(previous_training=None):
    """One bounded neighbor of the prior TRAINING winner, never holdout feedback."""
    base = {**default_mining_catalog(), "max_terms": 2, "candidate_budget": 32}
    if previous_training and previous_training["selected_candidate"] is not None:
        record = next(
            r for r in previous_training["records"] if r["candidate"] == previous_training["selected_candidate"]
        )
        atom = previous_training["catalog"]["factors"][record["atom_indices"][0]]
        window = atom["window"]
        # Alternate a nearby lookback, preserving all original options. The rule
        # is deliberately fixed in advance rather than fitted to holdout returns.
        variants = [dict(atom, window=x) for x in (max(2, window - 2), min(20, window + 2)) if x != window]
        for variant in variants:
            if variant not in base["factors"]:
                base["factors"].append(variant)
                break
    return base


def evolve(snapshot, config=DEFAULT_CONFIG, *, source="user_csv", market=None, train=80, test=40, gap=1, cycles=3):
    identity = _identity(snapshot, config, source, market)
    if any(type(x) is not int for x in (train, test, gap, cycles)) or not (
        60 <= train <= 240 and 22 <= test <= 120 and 1 <= gap <= 30 and 2 <= cycles <= 4
    ):
        raise ValueError("bounded strategy evolution: train 60..240, test 22..120, gap 1..30, cycles 2..4")
    end = train + gap + test
    windows = [(i * test, train + i * test, train + gap + i * test, end + i * test) for i in range(cycles)]
    if windows[-1][-1] > len(snapshot.bars):
        raise ValueError("insufficient sessions for all predeclared generations")
    catalog = next_catalog()
    _, candidates = enumerate_candidates(catalog)
    if test < max(c.strategy.compiled().warmup for c in candidates) + 2:
        raise ValueError("holdout lacks complete indicator warmup")
    incumbent = None
    folds = []
    previous = digest(
        encoded(
            {
                "schema": SCHEMA,
                "engine": ENGINE_CONTRACT_VERSION,
                "plan": [list(x) for x in windows],
                "catalog": catalog,
                "config": asdict(config),
            }
        )
    )
    prior_training = None
    for train_start, train_stop, test_start, test_stop in windows:
        catalog = next_catalog(prior_training)
        training = _segment(snapshot, market, train_start, train_stop)
        mined = mine(
            training[0], catalog, config, source="market_profile" if market else "user_csv", market=training[1]
        )
        selected = mined["selected_spec"]
        frozen = {
            "prior": previous,
            "training": mined["training_receipt_sha256"],
            "incumbent": incumbent,
            "challenger": selected,
        }
        commitment = digest(encoded(frozen))
        # No evaluation data were passed to mining; the selected challenger is now frozen.
        evaluation = _segment(snapshot, market, test_start, test_stop)
        comparison = compare(evaluation, config, incumbent, selected)
        body = {
            "train_from": str(training[0].bars[0].day),
            "train_through": str(training[0].bars[-1].day),
            "evaluate_from": str(evaluation[0].bars[0].day),
            "evaluate_through": str(evaluation[0].bars[-1].day),
            "training": mined,
            "commitment_sha256": commitment,
            "evaluation_sha256": evaluation[0].sha256,
            "incumbent_before": incumbent,
            "challenger": selected,
            **comparison,
        }
        previous = digest(encoded({"previous": previous, "generation": body}))
        folds.append({**body, "generation_sha256": previous})
        incumbent = comparison["incumbent_after"]
        prior_training = mined
    return {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        **identity,
        "plan": {"train": train, "test": test, "gap": gap, "cycles": cycles},
        "initial_catalog": next_catalog(),
        "folds": folds,
        "final_research_incumbent": incumbent,
        "chain_sha256": previous,
        "research_only": True,
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "limitations": "Sequential retrospective simulation; a prior holdout may become later training only after its date. Each test starts from cash. Adoption is only a research state, not independent forward proof or actual trading. Fresh untouched data are still needed.",
    }


def verify(snapshot, report, *, market=None):
    try:
        return (
            report["schema"] == SCHEMA
            and evolve(snapshot, Config(**report["config"]), source=report["source"], market=market, **report["plan"])
            == report
        )
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False
