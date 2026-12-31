"""Offline one-step conditional return model. Holdout observations never update parameters."""
from dataclasses import dataclass
from datetime import timedelta

from .financial_cognition import _exact, _identifier, _number, _time, evaluate
from .report import digest, encoded
from .shadow_audit import audit

INPUT = "evoquant.financial-shadow-input/1"


@dataclass
class Moments:
    count: int = 0
    wins: int = 0
    total: float = 0

    def observe(self, change):
        self.count += 1
        self.wins += int(change > 0)
        self.total += change

    @property
    def probability(self):
        return (self.wins + 1) / (self.count + 2)


class TransitionModel:
    """One instance per series. Constant space, one update per matured return."""
    def __init__(self):
        self.states = {key: Moments() for key in ("up", "flat", "down")}
        self.baseline = Moments()
        self.state = None
        self.frozen = False

    def advance(self, change, *, training):
        if training and self.frozen:
            raise ValueError("cannot train after holdout")
        self.frozen = not training
        if training and self.state is not None:
            self.states[self.state].observe(change)
            self.baseline.observe(change)
        self.state = "up" if change > 0 else "down" if change < 0 else "flat"

    def predict(self):
        group = self.states[self.state]
        if group.count < 8:
            return None
        return {"state": self.state, "samples": group.count, "p_up": group.probability,
                "mean_bps": group.total / group.count}


def _context(data):
    _exact(data, "schema cognition source bars train_size")
    if data["schema"] != INPUT:
        raise ValueError("invalid shadow input")
    base = data["cognition"]
    original = evaluate(base)
    req = original["request"]
    source = _identifier(data["source"])
    bars, split = data["bars"], data["train_size"]
    if (type(bars) is not list or type(split) is not int or not 10 <= split <= len(bars)-8
            or len(bars) > 10000 or req["phase"] != "monitor"):
        raise ValueError("monitor requires >=10 training and >=8 frozen observations, maximum 10000")
    cutoff = _time(req["as_of"])
    step = timedelta(minutes=req["horizon_minutes"])
    if _time(req["matures_at"]) - cutoff != step:
        raise ValueError("one fixed horizon required")
    return original, source, bars, split, cutoff, step


def _price(bar, expected):
    _exact(bar, "at available_at close")
    if _time(bar["at"]) != expected or _time(bar["available_at"]) != expected:
        raise ValueError("require contiguous point-in-time closes available at observation")
    return _number(bar["close"], "0.00000001", 10**12)


def study(data):
    return _study(data, _context(data))


def _study(data, context, *, collect_prices=None):
    original, source, bars, split, cutoff, step = context
    base, req = data["cognition"], original["request"]
    model = TransitionModel()
    loss = reference = net = stressed = 0.0
    scored = trades = 0
    misses = []
    cost = _number(base["risk"]["estimated_cost_bps"], 0, 10000)
    learning = {"predictions": 0, "squared_error_sum": 0.0, "recent_errors": []}
    previous = None
    for i, bar in enumerate(bars):
        price = _price(bar, cutoff - step * (len(bars)-1-i))
        if collect_prices is not None:
            collect_prices.append(price)
        if previous is not None:
            change = (price / previous - 1) * 10000
            if abs(change) > 10000:
                raise ValueError("return outside expert range")
            if 2 <= i < split:
                prior = model.predict()
                if prior:
                    learning["predictions"] += 1
                    learning["squared_error_sum"] += (prior["p_up"] - int(change > 0))**2
                    if (prior["p_up"] > .5) != (change > 0):
                        errors = learning["recent_errors"]
                        errors.append({"matured_at": bar["at"], "prior": prior, "actual_bps": change})
                        del errors[:-8]
            if i >= split:
                # Score the prior prediction before exposing this close as a feature.
                prediction = model.predict()
                if prediction:
                    up = int(change > 0)
                    scored += 1
                    loss += (prediction["p_up"] - up)**2
                    reference += (model.baseline.probability - up)**2
                    if prediction["p_up"] > .55 and prediction["mean_bps"] > 2 * cost:
                        trades += 1
                        net += change - cost
                        stressed += change - 2 * cost
                        if change <= 2 * cost and len(misses) < 8:
                            misses.append({"at": bar["at"], "state": prediction["state"],
                                           "gross_bps": change, "stressed_bps": change - 2 * cost})
            model.advance(change, training=i < split)
        previous = price

    forecast = model.predict()
    blockers = []
    if not forecast:
        blockers.append("insufficient_state_samples")
    if scored != len(bars)-split:
        blockers.append("incomplete_holdout_coverage")
    if loss >= reference:
        blockers.append("no_brier_improvement")
    if not trades or stressed <= 0:
        blockers.append("no_stressed_advantage")
    if forecast and (forecast["p_up"] <= .55 or forecast["mean_bps"] <= 2 * cost):
        blockers.append("weak_current_edge")

    # A shadow candidate may veto a research view, never upgrade it or vote twice.
    reasons = sorted(set(original["reasons"] + blockers))
    report = {
        "schema": "evoquant.financial-shadow/1", "input_sha256": digest(encoded(data)),
        "source": source, "series_sha256": digest(encoded(bars)), "request": req,
        "dataset_kind": base["dataset_kind"], "model": "transition-v1", "trained_through": bars[split-1]["at"],
        "training_feedback": learning,
        "training": {k: vars(v) for k, v in model.states.items()}, "forecast": forecast,
        "holdout": {"count": len(bars)-split, "scored": scored, "brier": loss/scored if scored else None,
                    "baseline_brier": reference/scored if scored else None, "signals": trades,
                    "sum_net_bps": net, "sum_double_cost_bps": stressed, "counterexamples": misses},
        "estimated_cost_bps": cost, "evidence_decision": original, "reasons": reasons,
        "disposition": "abstain" if reasons else "shadow_only",
        "route": "slow_research_requested" if reasons else "fast_local",
        "calibration_verified": False, "execution_enabled": False, "automatic_deployment": False,
        "model_calls": 0,
    }
    monitor = audit(bars, split, cost, report["holdout"], forecast)
    report["monitor"] = monitor
    if monitor["reasons"]:
        report["reasons"] = sorted(set(reasons + monitor["reasons"]))
        report["disposition"] = "abstain"
        report["route"] = "slow_research_requested"
    report["receipt_id"] = digest(encoded(report))
    return report


async def advise(data, adapter, *, approved=False, token_budget=0):
    """Recompute locally. Only a caller-authorized worker can see the bounded context."""
    import asyncio

    from .financial_cognition import run_research_advisor

    report = await asyncio.to_thread(study, data)
    if not approved or report["route"] != "slow_research_requested":
        return {"status": "not_requested", "model_calls": 0, "advisory": None}
    if approved is not True or not callable(adapter):
        raise ValueError("explicit approval and adapter required")
    decision = dict(report["evidence_decision"])
    decision.update(route=report["route"], reasons=report["reasons"], shadow_receipt=report["receipt_id"])
    del decision["receipt_id"]
    decision["receipt_id"] = digest(encoded(decision))

    def bounded(packet, budget):
        packet["shadow"] = {k: report[k] for k in ("receipt_id", "source", "series_sha256", "request",
                                                   "model", "forecast", "holdout", "monitor", "calibration_verified",
                                                   "estimated_cost_bps", "dataset_kind")}
        if len(encoded(packet)) > 32 << 10:
            raise ValueError("shadow context exceeds byte cap")
        return adapter(packet, budget)

    result = await asyncio.to_thread(run_research_advisor, decision, bounded, approved=True, token_budget=token_budget)
    facts = {f["id"]: f for f in decision["as_of_evidence"]}
    citations = {}
    for item in result["advisory"]["proposals"]:
        if not item["evidence_ids"] and item["action"] != "request_data":
            raise ValueError("uncited research request")
        for key in item["evidence_ids"]:
            citations[key] = facts[key]
    return {**result, "shadow_receipt": report["receipt_id"], "citations": citations}
