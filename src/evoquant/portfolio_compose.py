"""Frozen mining-to-portfolio handoff and a single local first-result receipt.

No evaluation return is computed before a portfolio commitment exists. The
commitment is local, not proof of external time registration or independence.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import FIELDS, load
from .engine import Config
from .factor_mining import default_mining_catalog, mine, verify_mining
from .independent_validation import _contained
from .portfolio import MAX_ASSETS, _identifier, load_portfolio, portfolio_report, write_demo
from .portfolio import SCHEMA as PORTFOLIO_SCHEMA
from .portfolio_integrity import CONTRACT, LEGACY_CONTRACT, EconomicPaths, report_contract
from .report import digest, encoded
from .strategy_dsl import SCHEMA as DSL_SCHEMA
from .strategy_research import REPORT_LIMIT, read_object, write_report

D = Decimal
PLAN_SCHEMA = "evoquant.portfolio-compose-input/1"
COMMIT_SCHEMA = "evoquant.portfolio-commitment/1"
RESULT_SCHEMA = "evoquant.portfolio-first-result/1"
MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_REPLAY_WORK = 1_500_000
CASH_SPEC = {"schema": DSL_SCHEMA, "expression": "close < 0", "parameters": {}}
FILES = (
    ("training_csv", "training_sha256", "train.csv", 32 * 1024 * 1024),
    ("mining_report", "mining_report_sha256", "mining.json", REPORT_LIMIT),
    ("evaluation_csv", "evaluation_sha256", "evaluation.csv", 32 * 1024 * 1024),
)
FIELDS_PLAN = {
    "schema",
    "currency",
    "config",
    "max_asset_weight",
    "rebalance_every",
    "risk_lookback",
    "allocation_mode",
    "top_k",
    "assets",
}
FIELDS_ASSET = {"symbol", "weight", *(key for pair in FILES for key in pair[:2])}


def _plan(path):
    plan = read_object(path)
    if set(plan) != FIELDS_PLAN or plan["schema"] != PLAN_SCHEMA:
        raise ValueError("invalid portfolio composition plan")
    if type(plan["top_k"]) is not int or not 1 <= plan["top_k"] <= 4:
        raise ValueError("top_k must be 1..4")
    if type(plan["assets"]) is not list or not 2 <= len(plan["assets"]) <= MAX_ASSETS:
        raise ValueError("composition needs 2..8 declared assets")
    if type(plan["config"]) is not dict or set(plan["config"]) != set(Config.__dataclass_fields__):
        raise ValueError("freeze every portfolio cost and risk parameter")
    Config(**plan["config"]).values()
    names = set()
    for entry in plan["assets"]:
        if type(entry) is not dict or set(entry) != FIELDS_ASSET:
            raise ValueError("invalid composition asset")
        name = _identifier(entry["symbol"])
        if name in names:
            raise ValueError("duplicate composition asset")
        names.add(name)
    return plan


def _equal_sleeves(ranked):
    """Equal weights to six decimal places, final sleeve receives exact remainder."""
    if not ranked:
        return [{"weight": "1", "spec": CASH_SPEC}]
    k = len(ranked)
    piece = (D(1) / k).quantize(D("0.000001"), rounding=ROUND_FLOOR)
    return [
        {"weight": str(piece if i < k - 1 else D(1) - piece * (k - 1)), "spec": rec["spec"]}
        for i, rec in enumerate(ranked)
    ]


def _selected(report, k):
    by_id = {r["candidate"]: r for r in report["records"]}
    chosen = []
    structures = set()
    # Do not fill all slots with equivalent atom sets with re-parenthesized operators.
    for identity in report["eligible_ranking"]:
        rec = by_id[identity]
        signature = tuple(sorted(rec["atom_indices"]))
        if signature in structures:
            continue
        structures.add(signature)
        chosen.append(rec)
        if len(chosen) == k:
            break
    return chosen


def _derive(bundle: Path, *, contract=CONTRACT):
    plan_path = bundle / "plan.json"
    plan = _plan(plan_path)
    root = plan_path.resolve().parent
    records = []
    portfolio_assets = []
    all_training_dates = []
    eval_dates = []
    work = 0
    size = 0
    seen_training = set()
    seen_evaluation = set()
    past_paths = EconomicPaths()
    prepared = []
    # Preflight every snapshot before running even a training replay; no portfolio outcomes.
    for entry in sorted(plan["assets"], key=lambda e: e["symbol"]):
        paths = {}
        for key, sha, _, limit in FILES:
            p = _contained(root, entry[key], entry[sha], limit)
            size += p.stat().st_size
            if size > MAX_INPUT_BYTES:
                raise ValueError("composition input byte budget exceeded")
            paths[key] = p
        training = load(paths["training_csv"])
        evaluation = load(paths["evaluation_csv"])
        if training.sha256 != entry["training_sha256"] or evaluation.sha256 != entry["evaluation_sha256"]:
            raise ValueError("composition input changed while reading")
        if training.sha256 in seen_training or evaluation.sha256 in seen_evaluation:
            raise ValueError("duplicate training or evaluation path across assets")
        seen_training.add(training.sha256)
        seen_evaluation.add(evaluation.sha256)
        if contract == CONTRACT:
            past_paths.add(entry["symbol"] + ":training", training)
            past_paths.add(entry["symbol"] + ":evaluation", evaluation)
        if len(training.bars) > 2000 or len(evaluation.bars) > 2000:
            raise ValueError("composition session bound exceeded")
        prepared.append((entry, paths, training, evaluation))
        all_training_dates.append(training.bars[-1].day)
        eval_dates.append(evaluation.bars[0].day)
    cutoff = max(all_training_dates)
    if any(d <= cutoff for d in eval_dates):
        raise ValueError("every evaluation asset must start strictly after ALL training cutoffs")
    for entry, paths, training, evaluation in prepared:
        report = read_object(paths["mining_report"], REPORT_LIMIT)
        if report.get("source") != "user_csv" or report.get("config") != plan["config"]:
            raise ValueError("same-currency generic mining report must use exact frozen portfolio config")
        if type(report.get("training_backtests")) is not int or report["training_backtests"] < 1:
            raise ValueError("invalid mining training work receipt")
        work += len(training.bars) * report["training_backtests"]
        if work > MAX_REPLAY_WORK:
            raise ValueError("aggregate mining replay budget exceeded")
        if not verify_mining(training, report):
            raise ValueError("mining report fails deterministic training replay")
        if report["training_cutoff"] != str(training.bars[-1].day):
            raise ValueError("mining training cutoff differs")
        chosen = _selected(report, plan["top_k"])
        sleeves = _equal_sleeves(chosen)
        records.append(
            {
                "symbol": entry["symbol"],
                "training_sha256": training.sha256,
                "mining_report_sha256": entry["mining_report_sha256"],
                "training_receipt_sha256": report["training_receipt_sha256"],
                "training_scope_sha256": report["training_scope_sha256"],
                "training_cutoff": report["training_cutoff"],
                "evaluation_sha256": evaluation.sha256,
                "selected_candidates": [r["candidate"] for r in chosen],
                "selected_atom_sets": [r["atom_indices"] for r in chosen],
                "sleeves": sleeves,
                "cash_only": not chosen,
            }
        )
        portfolio_assets.append(
            {
                "symbol": entry["symbol"],
                "csv": entry["evaluation_csv"],
                "sha256": entry["evaluation_sha256"],
                "weight": entry["weight"],
                "strategies": sleeves,
            }
        )
    portfolio = {
        "schema": PORTFOLIO_SCHEMA,
        "currency": plan["currency"],
        "config": plan["config"],
        "max_asset_weight": plan["max_asset_weight"],
        "rebalance_every": plan["rebalance_every"],
        "risk_lookback": plan["risk_lookback"],
        "allocation_mode": plan["allocation_mode"],
        "assets": portfolio_assets,
    }
    commitment = {
        **(
            {}
            if contract == LEGACY_CONTRACT
            else {
                "research_contract": CONTRACT,
                "data_integrity": past_paths.declaration(),
            }
        ),
        "schema": COMMIT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "plan_sha256": digest(encoded(plan)),
        "portfolio_manifest_sha256": digest(encoded(portfolio)),
        "training_cutoff": str(cutoff),
        "method": "verified mining ranking, distinct atom sets, top-k equal sleeves; empty asset stays cash",
        "evaluation_protocol": "fixed portfolio only, original/double cost, same-cost equal-hold and cash comparator; no evaluation re-selection",
        "assets": records,
        "local_commitment_only": True,
        "external_preregistration_verified": False,
        "independence_verified": False,
        "automatic_deployment": False,
    }
    return portfolio, commitment


def _freeze_file(source: Path, target: Path, expected: str, limit: int):
    with source.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit or digest(raw) != expected:
        raise ValueError("source changed while freezing composition")
    with target.open("xb") as file:
        file.write(raw)


def compose(plan_path: Path, bundle: Path) -> dict:
    """Create a new immutable local plan/portfolio commitment before outcomes."""
    plan = _plan(plan_path)
    root = plan_path.resolve().parent
    sources = []
    size = 0
    for entry in sorted(plan["assets"], key=lambda e: e["symbol"]):
        item = {}
        for key, sha, suffix, limit in FILES:
            p = _contained(root, entry[key], entry[sha], limit)
            size += p.stat().st_size
            if size > MAX_INPUT_BYTES:
                raise ValueError("composition input byte budget exceeded")
            item[key] = (p, sha, suffix, limit)
        sources.append((entry, item))
    bundle.mkdir(parents=True, exist_ok=False)
    (bundle / "inputs").mkdir()
    (bundle / "original-plan.json").write_bytes(encoded(plan))
    frozen = []
    for i, (entry, files) in enumerate(sources):
        local = {**entry}
        for key, (p, sha, suffix, limit) in files.items():
            dest = f"inputs/asset-{i}-{suffix}"
            _freeze_file(p, bundle / dest, entry[sha], limit)
            local[key] = dest
        frozen.append(local)
    (bundle / "plan.json").write_bytes(encoded({**plan, "assets": frozen}))
    portfolio, commitment = _derive(bundle)
    (bundle / "portfolio.json").write_bytes(encoded(portfolio))
    # Full manifest validation (alignment, prices, caps) is structural preflight only.
    load_portfolio(bundle / "portfolio.json")
    key = digest(encoded(commitment))
    with closing(sqlite3.connect(bundle / "commitment.sqlite")) as db, db:
        db.execute(
            "CREATE TABLE commitment(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, sha TEXT NOT NULL, first_result_sha TEXT)"
        )
        db.execute(
            "CREATE TABLE first_result(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, sha TEXT NOT NULL)"
        )
        db.execute("INSERT INTO commitment VALUES(1,?,?,NULL)", (encoded(commitment).decode(), key))
    (bundle / "commitment.json").write_bytes(encoded({"commitment_sha256": key, "commitment": commitment}))
    return {
        "status": "COMMITTED_BEFORE_OUTCOMES",
        "commitment_sha256": key,
        "commitment": commitment,
        "evaluation_accessed_for_returns": False,
    }


def _check_bundle(bundle: Path):
    if (
        bundle.is_symlink()
        or not bundle.is_dir()
        or (bundle / "commitment.sqlite").is_symlink()
        or not (bundle / "commitment.sqlite").is_file()
    ):
        raise ValueError("expected local composition bundle")
    frozen = read_object(bundle / "commitment.json")
    contract = report_contract(frozen["commitment"])
    portfolio, commitment = _derive(bundle, contract=contract)
    if read_object(bundle / "portfolio.json") != portfolio:
        raise ValueError("frozen portfolio differs from training-derived selection")
    load_portfolio(bundle / "portfolio.json", legacy=contract == LEGACY_CONTRACT)
    key = digest(encoded(commitment))
    if frozen != {"commitment_sha256": key, "commitment": commitment}:
        raise ValueError("frozen commitment file differs")
    return commitment, key


def _first_report(bundle: Path, key: str, commitment: dict):
    contract = report_contract(commitment)
    evaluated = (
        portfolio_report(bundle / "portfolio.json", contract=LEGACY_CONTRACT)
        if contract == LEGACY_CONTRACT
        else portfolio_report(bundle / "portfolio.json")
    )
    if evaluated.get("manifest_sha256") != commitment["portfolio_manifest_sha256"]:
        raise ValueError("evaluation manifest changed after commitment verification")
    return {
        **({} if contract == LEGACY_CONTRACT else {"research_contract": CONTRACT}),
        "schema": RESULT_SCHEMA,
        "commitment_sha256": key,
        "commitment": commitment,
        "portfolio": evaluated,
        "local_first_result": True,
        "external_preregistration_verified": False,
        "independence_verified": False,
        "automatic_deployment": False,
    }


def _stored(db, key, commitment):
    row = db.execute("SELECT body,sha,first_result_sha FROM commitment WHERE id=1").fetchone()
    if row is None or row[:2] != (encoded(commitment).decode(), key):
        raise ValueError("immutable journal commitment differs")
    result = db.execute("SELECT body,sha FROM first_result WHERE id=1").fetchone()
    if result is None:
        if row[2] is not None:
            raise ValueError("committed first result is missing; refusing a second evaluation")
        return None
    body, hash_ = result
    report = json.loads(body)
    if (
        row[2] != hash_
        or digest(encoded(report)) != hash_
        or report.get("commitment_sha256") != key
        or report.get("commitment") != commitment
    ):
        raise ValueError("first-result receipt integrity mismatch")
    return report


def run_committed(bundle: Path, commitment_sha256: str) -> dict:
    """Commit first result atomically; retries return the same receipt, not a new panel."""
    commitment, key = _check_bundle(bundle)
    if key != commitment_sha256:
        raise ValueError("supplied commitment digest differs")
    new = False
    with closing(sqlite3.connect(bundle / "commitment.sqlite", timeout=30, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        report = _stored(db, key, commitment)
        if report is None:
            report = _first_report(bundle, key, commitment)
            if len(encoded(report)) > REPORT_LIMIT:
                raise ValueError("first result exceeds report size limit")
            db.execute("INSERT INTO first_result VALUES(1,?,?)", (encoded(report).decode(), digest(encoded(report))))
            db.execute("UPDATE commitment SET first_result_sha=? WHERE id=1", (digest(encoded(report)),))
            new = True
        db.execute("COMMIT")
    # Recover a missing output after a committed process interruption; never overwrite a mismatch.
    target = bundle / "result.json"
    if target.exists():
        if read_object(target, REPORT_LIMIT) != report:
            raise ValueError("result file disagrees with committed first receipt")
    else:
        # Publish only a complete file; the DB remains the authoritative first receipt.
        fd, name = tempfile.mkstemp(prefix=".portfolio-result-", dir=bundle)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded(report))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(name, target)
            except FileExistsError:
                if read_object(target, REPORT_LIMIT) != report:
                    raise ValueError("concurrent result differs")
        finally:
            Path(name).unlink(missing_ok=True)

    return {
        "status": "FIRST_RESULT_COMMITTED" if new else "EXISTING_FIRST_RESULT",
        "commitment_sha256": key,
        "result_sha256": digest(encoded(report)),
        "report": report,
    }


def verify_committed(bundle: Path, commitment_sha256: str) -> bool:
    commitment, key = _check_bundle(bundle)
    if key != commitment_sha256:
        return False
    uri = (bundle / "commitment.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        report = _stored(db, key, commitment)
    return (
        report is not None
        and read_object(bundle / "result.json", REPORT_LIMIT) == report
        and _first_report(bundle, key, commitment) == report
    )


def write_compose_demo(root: Path):
    """Artificial synchronized training/evaluation splits; no real-market inference."""
    generic = write_demo(root)
    m = read_object(generic)
    entries = []
    for i, asset in enumerate(m["assets"]):
        rows = (root / asset["csv"]).read_text().splitlines()
        # 120 earlier records, 120 later records, no overlap.
        train = ("\n".join([",".join(FIELDS), *rows[1:121]]) + "\n").encode()
        test = ("\n".join([",".join(FIELDS), *rows[121:]]) + "\n").encode()
        train_path = root / f"training-{i}.csv"
        train_path.write_bytes(train)
        eval_path = root / f"evaluation-{i}.csv"
        eval_path.write_bytes(test)
        mined = mine(load(train_path), default_mining_catalog(), Config(**m["config"]))
        report_path = root / f"mining-{i}.json"
        write_report(report_path, mined)
        entries.append(
            {
                "symbol": asset["symbol"],
                "weight": asset["weight"],
                "training_csv": train_path.name,
                "training_sha256": digest(train),
                "mining_report": report_path.name,
                "mining_report_sha256": digest(report_path.read_bytes()),
                "evaluation_csv": eval_path.name,
                "evaluation_sha256": digest(test),
            }
        )
    plan = {
        "schema": PLAN_SCHEMA,
        **{
            k: m[k]
            for k in ("currency", "config", "max_asset_weight", "rebalance_every", "risk_lookback", "allocation_mode")
        },
        "top_k": 3,
        "assets": entries,
    }
    path = root / "compose-plan.json"
    path.write_bytes(encoded(plan))
    return path


def commitment_status(bundle: Path) -> dict:
    commitment, key = _check_bundle(bundle)
    uri = (bundle / "commitment.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        first = _stored(db, key, commitment)
    return {
        "status": "FIRST_RESULT_AVAILABLE" if first is not None else "COMMITTED_BEFORE_OUTCOMES",
        "commitment_sha256": key,
        "commitment": commitment,
        "first_result_sha256": None if first is None else digest(encoded(first)),
    }
