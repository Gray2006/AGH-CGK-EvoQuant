"""Financial cognition research kernel: causal evidence, expert arbitration and delayed feedback.

No model weights, provider, brokerage, network or order API is invoked. Inputs are
declared observations and specialist proposals, not authenticated financial forecasts.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .report import digest, encoded

INPUT = "evoquant.financial-cognition-input/1"
OUTPUT = "evoquant.financial-cognition/1"
FEEDBACK = "evoquant.financial-feedback/1"
ADVISORY = "evoquant.financial-research-advisory/1"
LIMIT = 2 << 20
MARKETS = {"CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT", "GENERIC"}
PHASES = {"training", "holdout", "monitor"}
REGIMES = {"trend", "range", "transition", "stress", "unknown"}
FAMILIES = {"trend", "reversal", "sector", "event", "fundamental", "macro", "liquidity"}
RELATIONS = {"supplies", "buys_from", "sector_member", "exposed_to", "competes_with", "event_link"}
ACTIONS = {"inspect_evidence", "compare_experts", "propose_counterfactual", "request_backtest", "request_data"}


def _exact(value, fields):
    if type(value) is not dict or set(value) != set(fields.split()):
        raise ValueError(f"expected exactly: {fields}")


def _identifier(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,96}", value):
        raise ValueError("invalid bounded identifier")
    return value


def _text(value):
    if type(value) is not str or not value.strip() or len(value) > 160:
        raise ValueError("invalid bounded evidence text")
    return value


def _sha(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("expected SHA-256 reference")
    return value


def _time(value):
    if type(value) is not str:
        raise ValueError("timezone-aware timestamp required")
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return t.astimezone(UTC)


def _canonical_time(value):
    return _time(value).isoformat()


def _decimal(value, low, high):
    if type(value) not in (int, float, str):
        raise ValueError("bounded decimal required")
    try:
        v = Decimal(str(value))
    except ArithmeticError as exc:
        raise ValueError("invalid decimal") from exc
    if not v.is_finite() or not Decimal(low) <= v <= Decimal(high):
        raise ValueError("decimal out of bounds")
    return v


def _number(value, low, high):
    return float(_decimal(value, low, high))


def _bool(value):
    if type(value) is not bool:
        raise ValueError("explicit Boolean required")
    return value


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _constant(value):
    raise ValueError(f"invalid JSON number {value}")


def read(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("explicit regular local input required")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("input exceeds 2 MiB")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)


def _facts(raw, cutoff):
    if type(raw) is not list or len(raw) > 256:
        raise ValueError("at most 256 declared evidence rows")
    by_id, known = {}, {}
    for f in raw:
        _exact(f, "id key source source_sha256 event_at published_at available_at subject predicate object")
        ident = _identifier(f["id"])
        key, src = _identifier(f["key"]), _identifier(f["source"])
        _sha(f["source_sha256"])
        event, published, available = (_time(f[x]) for x in ("event_at", "published_at", "available_at"))
        if max(event, published) > available or ident in by_id:
            raise ValueError("invalid evidence chronology or duplicate ID")
        _identifier(f["subject"])
        _identifier(f["predicate"])
        _text(f["object"])
        row = dict(f)
        row.update(event_at=event.isoformat(), published_at=published.isoformat(), available_at=available.isoformat())
        by_id[ident] = row
        if available > cutoff:
            continue
        slot = (key, src)
        current = known.get(slot)
        if current and current["available_at"] == row["available_at"]:
            # Same source and time with inconsistent information is ambiguous, not a revision.
            raise ValueError("ambiguous same-source revision")
        if not current or row["available_at"] > current["available_at"]:
            known[slot] = row
    facts = sorted(known.values(), key=lambda row: row["id"])
    by_key = defaultdict(set)
    for row in facts:
        by_key[row["key"]].add((row["subject"], row["predicate"], row["object"]))
    conflicts = sorted(key for key, values in by_key.items() if len(values) > 1)
    return {f["id"]: f for f in facts}, conflicts, len(by_id) - len(facts)


def _world(facts, instrument, conflicts):
    """Directed, declared relationship paths; graph connectivity is not causation."""
    out, paths = defaultdict(list), []
    for row in facts.values():
        if row["predicate"] in RELATIONS and row["key"] not in conflicts:
            out[row["subject"]].append(row)
    for first in out[instrument]:
        paths.append({"nodes": [instrument, first["object"]], "relations": [first["predicate"]],
                      "evidence_ids": [first["id"]]})
        for second in out[first["object"]]:
            if second["object"] not in {instrument, first["object"]}:
                paths.append({"nodes": [instrument, first["object"], second["object"]],
                              "relations": [first["predicate"], second["predicate"]],
                              "evidence_ids": [first["id"], second["id"]]})
            if len(paths) >= 64:
                break
        if len(paths) >= 64:
            break
    return paths[:64]


def evaluate(data):
    _exact(data, "schema dataset_kind request evidence experts risk")
    if data["schema"] != INPUT or data["dataset_kind"] not in {"synthetic", "authorized_local"}:
        raise ValueError("unknown financial cognition input")
    request = data["request"]
    _exact(request, "market instrument horizon_minutes as_of matures_at phase regime")
    if (request["market"] not in MARKETS or request["phase"] not in PHASES or request["regime"] not in REGIMES
            or type(request["horizon_minutes"]) is not int or not 1 <= request["horizon_minutes"] <= 525600):
        raise ValueError("invalid market, phase, regime or horizon")
    instrument = _identifier(request["instrument"])
    cutoff, mature = _time(request["as_of"]), _time(request["matures_at"])
    if mature <= cutoff or (mature-cutoff).total_seconds() < request["horizon_minutes"] * 60:
        raise ValueError("maturity cannot precede declared horizon")
    request = {**request, "as_of": cutoff.isoformat(), "matures_at": mature.isoformat()}
    facts, conflicts, excluded = _facts(data["evidence"], cutoff)
    risk = data["risk"]
    _exact(risk, "data_health liquidity risk_budget_ok estimated_cost_bps")
    health = risk["data_health"]
    liquidity = risk["liquidity"]
    if health not in {"healthy", "stale", "missing", "conflict"} or liquidity not in {"adequate", "thin", "unknown"}:
        raise ValueError("invalid risk declarations")
    risk_ok = _bool(risk["risk_budget_ok"])
    cost = _number(risk["estimated_cost_bps"], 0, 10000)
    reasons = []
    if health != "healthy":
        reasons.append("data_" + health)
    if liquidity != "adequate":
        reasons.append("liquidity_" + liquidity)
    if not risk_ok:
        reasons.append("risk_budget_rejected")
    if conflicts:
        reasons.append("evidence_conflict")
    if request["regime"] in {"unknown", "stress", "transition"}:
        reasons.append("regime_uncertain")

    proposals = data["experts"]
    if type(proposals) is not list or len(proposals) > 32:
        raise ValueError("at most 32 specialist proposals")
    families, other_horizons, ignored, seen, artifacts, claims = {}, [], [], set(), set(), set()
    for x in sorted(proposals, key=lambda x: str(x.get("id", "")) if type(x) is dict else ""):
        _exact(x, "id version family horizon_minutes assessed_at evidence_ids score gross_edge_bps")
        ident, version = _identifier(x["id"]), _identifier(x["version"])
        family = x["family"]
        if ident in seen or family not in FAMILIES:
            raise ValueError("duplicate proposal ID or invalid family")
        seen.add(ident)
        assessed = _time(x["assessed_at"])
        horizon = x["horizon_minutes"]
        if type(horizon) is not int or not 1 <= horizon <= 525600:
            raise ValueError("invalid expert horizon")
        ids = x["evidence_ids"]
        if type(ids) is not list or not 1 <= len(ids) <= 16 or len(set(ids)) != len(ids):
            raise ValueError("bounded unique evidence references required")
        for i in ids:
            _identifier(i)
        score = _number(x["score"], -1, 1)
        edge = _number(x["gross_edge_bps"], -10000, 10000)
        if assessed > cutoff or any(i not in facts or _time(facts[i]["available_at"]) > assessed for i in ids):
            ignored.append({"id": ident, "reason": "unavailable_evidence_or_time"})
            continue
        if horizon != request["horizon_minutes"]:
            other_horizons.append({"id": ident, "horizon_minutes": horizon, "score": score})
            continue
        if any(facts[i]["key"] in conflicts for i in ids):
            ignored.append({"id": ident, "reason": "conflicted_evidence"})
            continue
        # Identical artifact identity or fact content cannot create extra independent votes.
        footprint = {facts[i]["source_sha256"] for i in ids}
        claimset = {(facts[i]["subject"], facts[i]["predicate"], facts[i]["object"]) for i in ids}
        if family in families:
            prior = families[family]
            if prior["score"] != score or prior["gross_edge_bps"] != edge:
                reasons.append("same_family_conflict")
            ignored.append({"id": ident, "reason": "one_vote_per_family"})
            continue
        if not footprint - artifacts or not claimset - claims:
            ignored.append({"id": ident, "reason": "duplicate_evidence_footprint"})
            continue
        artifacts.update(footprint)
        claims.update(claimset)
        families[family] = {"id": ident, "version": version, "score": score, "gross_edge_bps": edge,
                            "evidence_ids": sorted(ids)}
    if ignored and any(x["reason"] in {"unavailable_evidence_or_time", "conflicted_evidence"} for x in ignored):
        reasons.append("unverified_specialist_evidence")
    if len(families) < 2:
        reasons.append("insufficient_expert_diversity")
    votes = list(families.values())
    positive, negative = any(v["score"] > 0.1 for v in votes), any(v["score"] < -0.1 for v in votes)
    if positive and negative:
        reasons.append("expert_direction_conflict")
    score = sum(v["score"] for v in votes) / len(votes) if votes else None
    edge = sum(v["gross_edge_bps"] for v in votes) / len(votes) if votes else None
    if score is not None and score <= 0.1:
        reasons.append("nonpositive_or_weak_consensus")
    if edge is None or edge <= 2 * cost:
        reasons.append("does_not_clear_double_cost")
    reasons = sorted(set(reasons))
    disposition = "abstain" if reasons else "research_consensus"
    route = "slow_research_requested" if reasons else "fast_local"
    report = {
        "schema": OUTPUT, "dataset_kind": data["dataset_kind"], "request": request,
        "as_of_evidence": list(facts.values()), "excluded_evidence_count": excluded,
        "conflicts": conflicts, "declared_world_paths": _world(facts, instrument, conflicts),
        "experts": families, "ignored_experts": ignored, "different_horizons_not_merged": other_horizons,
        "disposition": disposition, "route": route, "reasons": reasons, "research_score": score,
        "declared_gross_edge_bps": edge, "declared_double_cost_edge_bps": None if edge is None else edge-2*cost,
        "score_is_calibrated_probability": False, "source_verified": False, "independence_verified": False,
        "model_calls": 0, "automatic_deployment": False, "execution_enabled": False,
        "input_sha256": digest(encoded(data)),
        "warning": "Local declared evidence and untrained specialist aggregation; not a verified forecast, causal model or trading decision.",
    }
    report["receipt_id"] = digest(encoded(report))
    return report



def stress_scenarios(data):
    """Fixed, one-factor perturbations of the decision gate, not price backtests."""
    base = evaluate(data)
    cost = _number(data["risk"]["estimated_cost_bps"],0,10000)
    cases = {"double_declared_cost": {"estimated_cost_bps": min(10000, 2 * cost)},
             "liquidity_unavailable": {"liquidity":"unknown"}, "feed_stale": {"data_health":"stale"},
             "risk_budget_unavailable": {"risk_budget_ok":False}}
    rows = []
    for name, changes in cases.items():
        result = evaluate({**data, "risk":{**data["risk"], **changes}})
        rows.append({"case":name,"disposition":result["disposition"],"reasons":result["reasons"],
                     "double_cost_edge_bps":result["declared_double_cost_edge_bps"]})
    return {"schema":"evoquant.financial-cognition-sensitivity/1","base_receipt":base["receipt_id"],"base_disposition":base["disposition"],"cases":rows,
            "causal_effect_verified":False,"backtests":0,"model_calls":0,"execution_enabled":False}

def research_packet(report):
    """Bounded, asynchronous host interface. No LLM call or implicit cost."""
    _verify_receipt(report)
    return {
        "schema": "evoquant.financial-research-packet/1", "receipt_id": report["receipt_id"],
        "as_of": report["request"]["as_of"], "scope": report["request"]["instrument"],
        "reasons": report["reasons"], "evidence_refs": [
            {"id": ef["id"], "source_sha256": ef["source_sha256"], "available_at": ef["available_at"]}
            for ef in report["as_of_evidence"]
        ], "allowed_actions": sorted(ACTIONS), "max_proposals": 8, "authorization_required": True,
        "execution_enabled": False, "network_calls": 0,
    }


def validate_advisory(report, response):
    """A model may propose a structured research request, never mark facts verified."""
    packet = research_packet(report)
    _exact(response, "schema receipt_id proposals")
    if response["schema"] != ADVISORY or response["receipt_id"] != packet["receipt_id"]:
        raise ValueError("unbound advisory")
    proposals = response["proposals"]
    if type(proposals) is not list or len(proposals) > packet["max_proposals"]:
        raise ValueError("advisory budget exceeded")
    allowed = {r["id"] for r in packet["evidence_refs"]}
    for p in proposals:
        _exact(p, "action evidence_ids question")
        refs = p["evidence_ids"]
        if (p["action"] not in ACTIONS or type(refs) is not list or len(refs) > 16
                or len(set(refs)) != len(refs) or not set(refs) <= allowed):
            raise ValueError("advisory action or evidence exceeds scope")
        _text(p["question"])
    return {"schema": ADVISORY, "receipt_id": packet["receipt_id"], "proposals": proposals,
            "verified_claims": False, "automatic_deployment": False, "execution_enabled": False}



def run_research_advisor(report, adapter, *, approved=False, token_budget=0):
    """Call an explicitly supplied host adapter once, only on the slow route.

    The host must enforce its own provider budget and data permissions. A reported
    usage count is not an independent provider receipt. No model is bundled.
    """
    packet = research_packet(report)
    if not approved or report["route"] != "slow_research_requested":
        return {"status":"not_requested","model_calls":0,"advisory":None}
    if type(token_budget) is not int or not 1 <= token_budget <= 8192 or not callable(adapter):
        raise ValueError("explicit bounded host adapter and token budget required")
    # Compact evidence, no automatic full-context or user memory dump.
    cited = {ident for entry in report["experts"].values() for ident in entry["evidence_ids"]}
    world = {ident for path in report["declared_world_paths"] for ident in path["evidence_ids"]}
    conflict = set(report["conflicts"])
    instrument = report["request"]["instrument"]
    prioritized = sorted(report["as_of_evidence"], key=lambda row: (
        row["key"] not in conflict, row["id"] not in cited, row["subject"] != instrument,
        row["id"] not in world, row["id"]))
    packet["evidence"] = prioritized[:16]
    selected = {row["id"] for row in packet["evidence"]}
    packet["evidence_refs"] = [ref for ref in packet["evidence_refs"] if ref["id"] in selected]
    if len(encoded(packet)) > 32 << 10:
        raise ValueError("research packet exceeds context byte cap")
    allowed = frozenset(selected)
    result = deepcopy(adapter(deepcopy(packet), token_budget))
    _exact(result, "response input_tokens output_tokens")
    usage = [result["input_tokens"], result["output_tokens"]]
    if any(type(n) is not int or n < 0 for n in usage) or sum(usage) > token_budget:
        raise ValueError("unknown or exceeded adapter token budget")
    # Validate against the actually supplied subset, not the larger original store.
    response = validate_advisory(report, result["response"])
    if any(not set(item["evidence_ids"]) <= allowed for item in response["proposals"]):
        raise ValueError("advisory cites evidence not supplied to adapter")
    return {"status":"unverified_research_proposal","model_calls":1,"reported_tokens":sum(usage),
            "provider_usage_verified":False,"advisory":response}

def _verify_receipt(report):
    if type(report) is not dict or report.get("schema") != OUTPUT:
        raise ValueError("expected cognition report")
    receipt = report.get("receipt_id")
    if _sha(receipt) != digest(encoded({k:v for k,v in report.items() if k != "receipt_id"})):
        raise ValueError("cognition receipt integrity mismatch")


class Memory:
    """Independent lightweight financial receipt store; no general CGK chat modules."""
    def __init__(self, path):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("existing regular memory database required")

    @classmethod
    def create(cls, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(
                    "CREATE TABLE meta (schema TEXT PRIMARY KEY);"
                    "CREATE TABLE decisions (id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE, payload BLOB NOT NULL);"
                    "CREATE TABLE outcomes (id TEXT PRIMARY KEY REFERENCES decisions(id), payload BLOB NOT NULL, sha TEXT NOT NULL);"
                    "INSERT INTO meta VALUES ('evoquant.financial-memory/1');"
                )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return cls(path)

    @contextmanager
    def _db(self, write=False):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("missing memory")
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.path.resolve().as_uri()+f"?mode={mode}", uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if db.execute("SELECT schema FROM meta").fetchall() != [("evoquant.financial-memory/1",)]:
                    raise ValueError("wrong memory schema")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def remember(self, data):
        report = evaluate(data)
        receipt = report["receipt_id"]
        raw = encoded(report)
        request = report["request"]
        scope = digest(encoded({k:request[k] for k in ("market", "instrument", "horizon_minutes", "as_of")}))
        with self._db(True) as db:
            other = db.execute("SELECT id FROM decisions WHERE scope=?", (scope,)).fetchone()
            if other and other[0] != receipt:
                raise ValueError("same observation scope cannot be replayed as a new decision or phase")
            previous = db.execute("SELECT payload FROM decisions WHERE id=?", (receipt,)).fetchone()
            if previous and previous[0] != raw:
                raise ValueError("decision integrity mismatch")
            if not previous:
                if db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] >= 10000:
                    raise ValueError("bounded memory is full; create a separately scoped archive")
                db.execute("INSERT INTO decisions VALUES (?,?,?)", (receipt, scope, raw))
        return receipt

    def feedback(self, data, *, as_of):
        _exact(data, "schema receipt_id event_at available_at net_edge_bps benchmark_edge_bps evidence_sha256")
        if data["schema"] != FEEDBACK:
            raise ValueError("invalid outcome schema")
        receipt = _sha(data["receipt_id"])
        event, available, cutoff = _time(data["event_at"]), _time(data["available_at"]), _time(as_of)
        net, bench = (_number(data[k], -10000, 10000) for k in ("net_edge_bps", "benchmark_edge_bps"))
        _sha(data["evidence_sha256"])
        with self._db(True) as db:
            row = db.execute("SELECT payload FROM decisions WHERE id=?", (receipt,)).fetchone()
            if not row:
                raise ValueError("unknown decision")
            report = json.loads(row[0])
            _verify_receipt(report)
            if report["receipt_id"] != receipt or not _time(report["request"]["matures_at"]) <= event <= available <= cutoff:
                raise ValueError("outcome not mature or available at cutoff")
            if report["disposition"] != "research_consensus":
                category = "abstained_outcome"
            else:
                category = "benchmark_outperformed" if net > max(0, bench) else "benchmark_not_outperformed"
            result = {**data, "event_at": event.isoformat(), "available_at": available.isoformat(),
                      "category": category, "phase": report["request"]["phase"],
                      "training_candidate": report["request"]["phase"] == "training" and report["disposition"] == "research_consensus"}
            raw = encoded(result)
            prior = db.execute("SELECT payload,sha FROM outcomes WHERE id=?", (receipt,)).fetchone()
            if prior and (prior[0] != raw or prior[1] != digest(raw)):
                raise ValueError("conflicting feedback or stored digest")
            if not prior:
                db.execute("INSERT INTO outcomes VALUES (?,?,?)", (receipt, raw, digest(raw)))
        return result

    def audit(self, *, as_of):
        cutoff = _time(as_of)
        counts, receipts = Counter(), []
        with self._db() as db:
            for ident, scope, raw, outcome, sha in db.execute(
                "SELECT d.id,d.scope,d.payload,o.payload,o.sha FROM decisions d LEFT JOIN outcomes o ON d.id=o.id ORDER BY d.id"
            ):
                report = json.loads(raw)
                _verify_receipt(report)
                request = report["request"]
                expected_scope = digest(encoded({k:request[k] for k in ("market", "instrument", "horizon_minutes", "as_of")}))
                if report["receipt_id"] != ident or scope != expected_scope:
                    raise ValueError("decision identity mismatch")
                if _time(report["request"]["as_of"]) > cutoff:
                    continue
                counts["decisions"] += 1
                if outcome is None:
                    counts["pending"] += 1
                    continue
                if digest(outcome) != sha:
                    raise ValueError("outcome integrity mismatch")
                row = json.loads(outcome)
                if row["receipt_id"] != ident or row["phase"] != report["request"]["phase"]:
                    raise ValueError("feedback identity mismatch")
                expected_eligible = report["request"]["phase"] == "training" and report["disposition"] == "research_consensus"
                net, bench = (_number(row[k], -10000, 10000) for k in ("net_edge_bps", "benchmark_edge_bps"))
                expected_category = ("abstained_outcome" if report["disposition"] != "research_consensus"
                                     else "benchmark_outperformed" if net > max(0, bench) else "benchmark_not_outperformed")
                if (row["training_candidate"] is not expected_eligible or row["category"] != expected_category
                        or not _time(report["request"]["matures_at"]) <= _time(row["event_at"]) <= _time(row["available_at"])):
                    raise ValueError("feedback semantics mismatch")
                if _time(row["available_at"]) > cutoff:
                    counts["pending"] += 1
                    continue
                counts[row["category"]] += 1
                if row["training_candidate"] and report["request"]["phase"] == "training":
                    # Opaque candidate categories for host review only. No raw returns, instruments or text in CGK export.
                    receipts.append({"sample_id": ident, "label": row["category"],
                                     "passed": row["category"] == "benchmark_outperformed"})
        return {"counts": dict(counts), "cgk_training_candidates": receipts, "cgk_writes": 0, "requires_host_replay_before_learning": True,
                "model_calls": 0, "automatic_deployment": False, "source_verified": False}


def research(data):
    """Dispatch desktop and CLI inputs without changing the original receipt format."""
    from .financial_shadow import INPUT as SHADOW
    from .financial_shadow import study

    if isinstance(data, dict) and data.get("schema") == SHADOW:
        return study(data)
    return evaluate(data)
