"""Host-bounded CGK active exploration of training-only parameter spaces."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from decimal import Decimal, localcontext
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .cgk_compat import bind_frozen_version, require_supported
from .engine import Config, run
from .factor_family import catalog_candidates, default_catalog, training_scope
from .report import digest, encoded
from .strategy_research import MAX_FACTOR_WORK, MAX_WORK, _factor_work, _gate, _identity
from .walkforward import stress_config

SCHEMA = "evoquant.factor-exploration/1"
REVIEW_SCHEMA = "evoquant.factor-exploration-review/1"
MAX_BUDGET = 16
D = Decimal
DEFAULT_CONFIG = Config()


def exploration_catalog() -> dict:
    catalog = default_catalog()
    for entry in catalog["families"]:
        entry["grid"]["parameters"]["p_period"] = [5, 8, 12, 16, 20]
    return catalog


def _runtime():
    try:
        from agh_cgk import __version__ as version
        from agh_cgk.exploration import next_point
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; install .[cgk] for active exploration") from exc
    require_supported(version)
    return version, next_point


def prepare(snapshot, catalog, config, source, market):
    version, policy = _runtime()
    normalized, groups = catalog_candidates(catalog)
    if any(sum(len(v) > 1 for v in group.grid["parameters"].values()) != 1 for group in groups):
        raise ValueError("active exploration requires exactly one varying ordered axis per family")
    _identity(snapshot, config, source, market)
    variants = [v for group in groups for v in group.variants]
    warmup = max(max(s.compiled().warmup for s in variants), 20)
    n = len(snapshot.bars)
    if (
        n < warmup + 2
        or 2 * n * len(variants) > MAX_WORK
        or 2 * n * sum(_factor_work(v) for v in variants) > MAX_FACTOR_WORK
    ):
        raise ValueError("training requires adequate warmup and bounded work")
    scope = training_scope(snapshot, config, market, normalized, source)
    manifest = {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "cgk_version": version,
        "policy": "cgk.next_point-v1 with host bounded family schedule",
        "scope_sha256": scope,
        "catalog": normalized,
        "config": asdict(config),
        "source": source,
        "training_input_sha256": snapshot.sha256,
        "training_first": str(snapshot.bars[0].day),
        "training_cutoff": str(snapshot.bars[-1].day),
        "training_sessions": n,
        "market_profile_sha256": market.profile_sha256 if market else None,
        "total_declared_candidates": len(variants),
    }
    return manifest, {g.name: g for g in groups}, policy


def _choose(groups, records, next_point):
    observed = {name: {} for name in groups}
    for record in records:
        observed[record["family"]][record["index"]] = record["eligible"]
    options = []
    ranks = {"boundary": 0, "endpoint": 1, "coverage": 2}
    for name, group in groups.items():
        history = observed[name]
        pick = next_point(history, 0, len(group.variants) - 1, ())
        if pick is None:
            continue
        index, reason, source = pick
        if reason not in ranks or source is not None or not 0 <= index < len(group.variants) or index in history:
            raise ValueError("CGK proposal outside host-approved unexplored candidate space")
        options.append(((ranks[reason], len(history), name), (name, index, reason)))
    return min(options)[1] if options else None


def _measure(snapshot, config, market, group, index, reason):
    strategy = group.variants[index]
    policy = market.execution if market else None
    stressed = stress_config(config)
    stress_policy = (
        replace(policy, buy_fee_bps=policy.buy_fee_bps * 2, sell_fee_bps=policy.sell_fee_bps * 2) if policy else None
    )
    base = run(snapshot, config, strategy, execution=policy)["metrics"]
    cost = run(snapshot, stressed, strategy, execution=stress_policy)["metrics"]
    return {
        "family": group.name,
        "index": index,
        "reason": reason,
        "candidate": strategy.compiled().identity,
        "spec": strategy.spec(),
        "base": base,
        "double_cost": cost,
        "eligible": _gate(base) and _gate(cost),
    }


def _load(db, manifest, groups, next_point, *, audit=False, snapshot=None, config=None, market=None):
    rows = db.execute("SELECT seq,body,receipt FROM eq_explore_probes ORDER BY seq").fetchall()
    records = []
    previous = digest(encoded(manifest))
    if len(rows) > manifest["total_declared_candidates"]:
        raise ValueError("too many stored probes")
    for number, body, receipt in rows:
        try:
            record = json.loads(body)
            pick = _choose(groups, records, next_point)
            if pick is None:
                raise ValueError("extra probe")
            name, index, reason = pick
            group = groups[name]
            expected_identity = group.variants[index].compiled().identity
            if (record["family"], record["index"], record["reason"], record["candidate"]) != (
                name,
                index,
                reason,
                expected_identity,
            ):
                raise ValueError("stored proposal differs from CGK replay")
            if record["spec"] != group.variants[index].spec() or type(record["eligible"]) is not bool:
                raise ValueError("stored spec or gate differs")
            if record["eligible"] != (_gate(record["base"]) and _gate(record["double_cost"])):
                raise ValueError("stored gate differs")
            if audit and record != _measure(snapshot, config, market, group, index, reason):
                raise ValueError("stored metrics differ from independent training replay")
            if number != len(records) + 1 or receipt != digest(
                encoded({"previous": previous, "record": record, "seq": number})
            ):
                raise ValueError("training receipt chain mismatch")
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid stored exploration receipt") from exc
        records.append(record)
        previous = receipt
    return records, previous


def _candidate(groups, records):
    lookups = {(r["family"], r["index"]): r for r in records}
    ranked = []
    for name, group in groups.items():
        for i in range(1, len(group.variants) - 1):
            neighbours = [lookups.get((name, j)) for j in (i - 1, i, i + 1)]
            if any(r is None or not r["eligible"] for r in neighbours):
                continue
            scores = [min(D(r["base"]["net_return"]), D(r["double_cost"]["net_return"])) for r in neighbours]
            with localcontext() as ctx:
                ctx.prec = 40
                spread = max(scores) - min(scores)
            if spread > D("0.05"):
                continue
            row = neighbours[1]
            ranked.append(
                (
                    -min(scores),
                    spread,
                    D(row["base"]["max_drawdown"]),
                    row["candidate"],
                    {
                        "family": name,
                        "candidate": row["candidate"],
                        "spec": row["spec"],
                        "measured_neighbours": [r["candidate"] for r in neighbours],
                        "worst_local_return": str(min(scores)),
                        "local_return_spread": str(spread),
                    },
                )
            )
    return min(ranked, key=lambda x: x[:4])[-1] if ranked else None


def explore(
    snapshot,
    catalog,
    db_path: Path,
    config=DEFAULT_CONFIG,
    *,
    source="user_csv",
    market=None,
    budget=4,
    seal=False,
    audit=False,
):
    """Run bounded new probes, commit each separately, and optionally freeze an audited winner.

    The caller supplies training-only data. No external/holdout file or model
    exists in this function. Ordinary resume checks the deterministic receipt
    chain; explicit audit/seal independently reruns every stored measurement.
    """
    if type(budget) is not int or not 0 <= budget <= MAX_BUDGET or type(seal) is not bool or type(audit) is not bool:
        raise ValueError("invalid exploration budget or mode")
    if audit and budget:
        raise ValueError("audit requires zero new-probe budget")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("exploration journal must be a regular local SQLite file")
    if budget == 0 and not db_path.is_file():
        raise ValueError("zero-budget audit/seal requires an existing exploration journal")
    manifest, groups, next_point = prepare(snapshot, catalog, config, source, market)
    runtime_version = manifest["cgk_version"]
    db_path.parent.mkdir(parents=True, exist_ok=True)
    new = 0
    audited_count = 0
    sealed = None
    readonly = budget == 0 and not seal
    location = db_path.resolve().as_uri() + "?mode=ro" if readonly else db_path
    begin = "BEGIN" if readonly else "BEGIN IMMEDIATE"
    with closing(sqlite3.connect(location, uri=readonly, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=30000")
        db.execute(begin)
        if not readonly:
            db.execute(
                "CREATE TABLE IF NOT EXISTS eq_explore_manifest(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS eq_explore_probes(seq INTEGER PRIMARY KEY, body TEXT NOT NULL, receipt TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS eq_explore_seal(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)"
            )
        frozen = db.execute("SELECT body FROM eq_explore_manifest WHERE id=1").fetchone()
        body = encoded(manifest).decode()
        if frozen is None:
            if budget == 0:
                raise ValueError("no existing exploration manifest to audit")
            db.execute("INSERT INTO eq_explore_manifest VALUES(1,?)", (body,))
        elif frozen[0] != body:
            manifest = bind_frozen_version(
                manifest, frozen[0], error="exploration journal already bound to another training input or catalog"
            )
        db.execute("COMMIT")
        while True:
            db.execute(begin)
            records, chain = _load(db, manifest, groups, next_point)
            existing = db.execute("SELECT body FROM eq_explore_seal WHERE id=1").fetchone()
            chosen = _candidate(groups, records)
            next_pick = _choose(groups, records, next_point)
            expected_seal = {
                "scope_sha256": manifest["scope_sha256"],
                "training_cutoff": manifest["training_cutoff"],
                "catalog_sha256": digest(encoded(manifest["catalog"])),
                "training_receipt_sha256": chain,
                "measured_candidates": len(records),
                "declared_candidates": manifest["total_declared_candidates"],
                "search_complete": next_pick is None,
                "selection": chosen,
                "review_hypothesis": None if chosen is None else {"id": "cgk_training_winner", "spec": chosen["spec"]},
                "automatic_deployment": False,
            }
            if existing is not None:
                if existing[0] != encoded(expected_seal).decode():
                    raise ValueError("sealed candidate conflicts with training receipts")
                sealed = expected_seal
                if audit or seal:
                    _load(db, manifest, groups, next_point, audit=True, snapshot=snapshot, config=config, market=market)
                    audited_count = len(records)
                db.execute("COMMIT")
                break
            if new < budget and next_pick is not None:
                name, index, reason = next_pick
                record = _measure(snapshot, config, market, groups[name], index, reason)
                sequence = len(records) + 1
                receipt = digest(encoded({"previous": chain, "record": record, "seq": sequence}))
                db.execute("INSERT INTO eq_explore_probes VALUES(?,?,?)", (sequence, encoded(record).decode(), receipt))
                db.execute("COMMIT")
                new += 1
                continue
            if audit or seal:
                _load(db, manifest, groups, next_point, audit=True, snapshot=snapshot, config=config, market=market)
                audited_count = len(records)
            if seal:
                sealed = expected_seal
                db.execute("INSERT INTO eq_explore_seal VALUES(1,?)", (encoded(sealed).decode(),))
            db.execute("COMMIT")
            break
    return {
        "schema": SCHEMA,
        "manifest": manifest,
        "runtime_cgk_version": runtime_version,
        "probes": records,
        "training_receipt_sha256": chain,
        "new_probes": new,
        "new_training_backtests": new * 2,
        "independent_audit_backtests": audited_count * 2,
        "remaining_candidates": manifest["total_declared_candidates"] - len(records),
        "next_proposal": None
        if next_pick is None or sealed is not None
        else {"family": next_pick[0], "index": next_pick[1], "reason": next_pick[2]},
        "provisional_selection": chosen,
        "sealed": sealed,
        "model_calls": 0,
        "model_tokens": 0,
        "holdout_accessed": False,
        "automatic_deployment": False,
        "warning": "CGK chooses unmeasured predeclared ordinal points using training gates only. A partial plateau is provisional until explicitly frozen; no proof of profitability or arbitrary strategy invention.",
    }


def review(snapshot, catalog, db_path, external_manifest, config=DEFAULT_CONFIG, *, source="user_csv", market=None):
    """Verify a sealed training choice, then separately run a fixed external report."""
    from .independent_validation import validation_report
    from .strategy_research import read_object

    trained = explore(snapshot, catalog, db_path, config, source=source, market=market, budget=0, audit=True)
    sealed = trained["sealed"]
    if not sealed or not sealed["review_hypothesis"]:
        raise ValueError("seal an eligible training plateau before independent review")
    m = read_object(external_manifest)
    if m.get("training_cutoff") != sealed["training_cutoff"] or m.get("hypotheses") != [sealed["review_hypothesis"]]:
        raise ValueError("external validation must use exactly the sealed hypothesis and training cutoff")
    external_config = m.get("config")
    expected_config = trained["manifest"]["config"]
    if market:
        if not all("profile" in e for e in m.get("episodes", [])):
            raise ValueError("market-profile training requires declared profiles in external review")
        expected_config = {**expected_config, "fee_fixed": Config().fee_fixed, "fee_bps": Config().fee_bps}
    elif any("profile" in e for e in m.get("episodes", [])):
        raise ValueError("generic training review requires generic external samples")
    if external_config != expected_config:
        raise ValueError("review must preserve frozen risk and cost configuration")
    return {
        "schema": REVIEW_SCHEMA,
        "sealed_training": sealed,
        "validation": validation_report(external_manifest),
        "holdout_ingested_by_cgk": False,
        "selection_modified": False,
        "automatic_deployment": False,
    }
