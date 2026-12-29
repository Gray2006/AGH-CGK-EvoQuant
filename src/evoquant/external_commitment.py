"""One local external-validation commitment and one atomic first-result receipt.

A journal records the validated external panel and fixed method before this
entry point computes outcomes. The caller should preserve its commitment hash
outside the journal. Nothing here proves that an operator had not seen data
or results elsewhere, externally preregistered a study, or established
statistical independence. There is deliberately no deployment channel.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .engine import Config
from .independent_validation import (
    PreparedValidation,
    prepare_validation,
    validation_protocol,
    validation_report_prepared,
)
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT

COMMITMENT_SCHEMA = "evoquant.external-commitment/1"
RECEIPT_SCHEMA = "evoquant.external-first-result/1"
MAX_COMMITMENT_BYTES = 1024 * 1024
MAX_RECEIPT_BYTES = REPORT_LIMIT
_HASH = re.compile(r"[0-9a-f]{64}")
_TABLES = {"external_commitment", "external_first_result"}
_NOTICE = (
    "Local commitment/first-result ordering only. File hashes, local records and declared episode "
    "independence do not establish external preregistration, unseen data, statistical independence, "
    "financial profitability or permission to deploy. Another journal/panel is a separate exploratory exercise."
)


def _sha(value):
    if type(value) is not str or not _HASH.fullmatch(value):
        raise ValueError("expected lowercase SHA-256")
    return value


def _stamp(body: dict, key: str) -> dict:
    return {**body, key: digest(encoded(body))}


def _check_stamp(record: dict, key: str) -> str:
    if type(record) is not dict:
        raise ValueError("record must be an object")
    expected = _sha(record.get(key))
    body = {k: v for k, v in record.items() if k != key}
    if expected != digest(encoded(body)):
        raise ValueError("journal receipt digest mismatch")
    return expected


def _sealed_binding(prepared: PreparedValidation, trained: dict | None) -> dict | None:
    if trained is None:
        return None
    # The caller obtains this envelope by independently auditing the original
    # exploration journal. We bind and check its contents, not its provenance.
    if (
        type(trained) is not dict
        or trained.get("schema") != "evoquant.factor-exploration/1"
        or trained.get("holdout_accessed") is not False
        or trained.get("automatic_deployment") is not False
        or trained.get("new_probes") != 0
        or trained.get("new_training_backtests") != 0
    ):
        raise ValueError("sealed training requires a zero-budget audited exploration envelope")
    manifest = trained.get("manifest")
    seal = trained.get("sealed")
    if type(manifest) is not dict or type(seal) is not dict or manifest.get("schema") != trained["schema"]:
        raise ValueError("invalid sealed training manifest or receipt")
    if seal.get("automatic_deployment") is not False or type(seal.get("review_hypothesis")) is not dict:
        raise ValueError("seal an eligible training hypothesis before commitment")
    if (
        prepared.cutoff_text != seal.get("training_cutoff")
        or prepared.manifest["hypotheses"] != [seal["review_hypothesis"]]
        or manifest.get("training_cutoff") != seal.get("training_cutoff")
    ):
        raise ValueError("external commitment must use the exact sealed hypothesis and cutoff")
    scope = _sha(seal.get("scope_sha256"))
    training_receipt = _sha(seal.get("training_receipt_sha256"))
    if (
        scope != manifest.get("scope_sha256")
        or training_receipt != trained.get("training_receipt_sha256")
        or _sha(seal.get("catalog_sha256")) != digest(encoded(manifest.get("catalog")))
    ):
        raise ValueError("sealed training receipt or identity mismatch")
    measured, declared = seal.get("measured_candidates"), seal.get("declared_candidates")
    if (
        type(measured) is not int
        or type(declared) is not int
        or not 1 <= measured <= declared <= 16
        or type(trained.get("independent_audit_backtests")) is not int
        or trained["independent_audit_backtests"] != measured * 2
        or type(trained.get("probes")) is not list
        or len(trained["probes"]) != measured
    ):
        raise ValueError("sealed training does not carry a complete audit declaration")
    selection = seal.get("selection")
    if type(selection) is not dict or selection.get("spec") != seal["review_hypothesis"].get("spec"):
        raise ValueError("sealed candidate specification mismatch")
    strategy = next(iter(prepared.strategies.values()))
    if _sha(selection.get("candidate")) != strategy.compiled().identity:
        raise ValueError("sealed candidate identity mismatch")
    expected_config = manifest.get("config")
    if type(expected_config) is not dict or set(expected_config) != set(Config.__dataclass_fields__):
        raise ValueError("sealed training must freeze all risk configuration")
    Config(**expected_config).values()
    if manifest.get("source") == "market_profile":
        _sha(manifest.get("market_profile_sha256"))
        if any(market is None for _, market, _ in prepared.data.values()):
            raise ValueError("market-profile training requires declared profiles in external commitment")
        expected_config = {**expected_config, "fee_fixed": Config().fee_fixed, "fee_bps": Config().fee_bps}
    elif (
        manifest.get("source") not in {"synthetic", "user_csv"}
        or manifest.get("market_profile_sha256") is not None
        or any(market is not None for _, market, _ in prepared.data.values())
    ):
        raise ValueError("generic training requires generic external samples")
    if prepared.manifest["config"] != expected_config:
        raise ValueError("external commitment must preserve sealed risk and cost configuration")

    frozen = {"manifest": manifest, "sealed": seal}
    return {
        "context": frozen,
        "context_sha256": digest(encoded(frozen)),
        "training_scope_sha256": scope,
        "training_receipt_sha256": training_receipt,
        "audit_declared_by_caller": True,
        "training_journal_authenticated_here": False,
    }


def _expected_commitment(prepared: PreparedValidation, sealed_training: dict | None) -> dict:
    inputs = []
    entries = {entry["id"]: entry for entry in prepared.manifest["episodes"]}
    for name, (snapshot, market, fingerprint) in sorted(prepared.data.items()):
        entry = entries[name]
        inputs.append(
            {
                "episode": name,
                "data_sha256": digest(snapshot.raw),
                "snapshot_sha256": snapshot.sha256,
                "profile_file_sha256": entry.get("profile_sha256"),
                "market_profile_sha256": market.profile_sha256 if market else None,
                "path_fingerprint": fingerprint,
                "first": str(snapshot.bars[0].day),
                "last": str(snapshot.bars[-1].day),
                "sessions": len(snapshot.bars),
            }
        )
    return _stamp(
        {
            "schema": COMMITMENT_SCHEMA,
            "record_order": 1,
            "manifest": prepared.manifest,
            "manifest_sha256": digest(encoded(prepared.manifest)),
            "verified_inputs": inputs,
            "fixed_hypotheses": {
                k: {"spec": v.spec(), "bound_expression_sha256": v.compiled().identity}
                for k, v in prepared.strategies.items()
            },
            "method": validation_protocol(),
            "sealed_training": _sealed_binding(prepared, sealed_training),
            "classification": "local_commitment_not_external_preregistration",
            "external_preregistration_verified": False,
            "independence_verified": False,
            "outcomes_computed_by_commit": False,
            "automatic_deployment": False,
            "warning": _NOTICE,
        },
        "commitment_sha256",
    )


def _expected_receipt(commitment: dict, validation: dict) -> dict:
    if validation.get("manifest_sha256") != commitment["manifest_sha256"]:
        raise ValueError("validation result does not match commitment manifest")
    return _stamp(
        {
            "schema": RECEIPT_SCHEMA,
            "record_order": 2,
            "commitment_sha256": commitment["commitment_sha256"],
            "validation_sha256": digest(encoded(validation)),
            "validation": validation,
            "classification": "local_first_result_not_external_confirmation",
            "external_preregistration_verified": False,
            "independence_verified": False,
            "automatic_deployment": False,
            "warning": _NOTICE,
        },
        "receipt_sha256",
    )


def _check_db_path(
    db_path: Path, manifest_path: Path | None = None, prepared: PreparedValidation | None = None
) -> Path:
    db_path = Path(db_path)
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("external commitment journal must be a regular local database")
    if manifest_path is not None:
        manifest_path = Path(manifest_path).resolve()
        target = db_path.resolve()
        if target == manifest_path:
            raise ValueError("journal cannot overwrite a manifest")
        if prepared:
            for entry in prepared.manifest["episodes"]:
                for key in ("csv", "profile"):
                    if key in entry and target == (manifest_path.parent / entry[key]).resolve():
                        raise ValueError("journal cannot overwrite an input data or profile file")
    return db_path


@contextmanager
def _transaction(db_path: Path, *, write: bool, create: bool = False):
    db_path = _check_db_path(db_path)
    if create:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    elif not db_path.is_file():
        raise ValueError("external commitment journal does not exist")
    # Existing-file mode supports hot-journal crash recovery while never
    # implicitly creating a journal during evaluation or verification.
    uri = db_path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            objects = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
            if create and not objects:
                conn.execute(
                    "CREATE TABLE external_commitment(id INTEGER PRIMARY KEY CHECK(id=1), "
                    "body BLOB NOT NULL, first_result_sha256 TEXT)"
                )
                conn.execute(
                    "CREATE TABLE external_first_result(id INTEGER PRIMARY KEY CHECK(id=1), "
                    "body BLOB NOT NULL, FOREIGN KEY(id) REFERENCES external_commitment(id))"
                )
            elif objects != _TABLES:
                raise ValueError("not a dedicated external commitment journal")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def _decode(raw: bytes, limit: int) -> dict:
    if type(raw) is not bytes or len(raw) > limit:
        raise ValueError("invalid bounded journal record")
    try:
        value = json.loads(raw)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("invalid journal JSON") from exc
    if type(value) is not dict or encoded(value) != raw:
        raise ValueError("noncanonical journal record")
    return value


def _load(conn, *, allow_empty: bool = False) -> tuple[dict | None, dict | None]:
    headers = conn.execute("SELECT id, length(body), first_result_sha256 FROM external_commitment").fetchall()
    results = conn.execute("SELECT id, length(body) FROM external_first_result").fetchall()
    if not headers and allow_empty and not results:
        return None, None
    if len(headers) != 1 or headers[0][0] != 1 or not 0 < headers[0][1] <= MAX_COMMITMENT_BYTES:
        raise ValueError("missing, oversized or duplicate external commitment")
    commitment = _decode(
        conn.execute("SELECT body FROM external_commitment WHERE id=1").fetchone()[0], MAX_COMMITMENT_BYTES
    )
    commitment_hash = _check_stamp(commitment, "commitment_sha256")
    if commitment.get("schema") != COMMITMENT_SCHEMA or commitment.get("record_order") != 1:
        raise ValueError("unsupported commitment schema or order")
    marker = headers[0][2]
    if not results and marker is None:
        return commitment, None
    if len(results) != 1 or results[0][0] != 1 or not 0 < results[0][1] <= MAX_RECEIPT_BYTES:
        raise ValueError("missing, oversized or duplicate first result")
    receipt = _decode(
        conn.execute("SELECT body FROM external_first_result WHERE id=1").fetchone()[0], MAX_RECEIPT_BYTES
    )
    receipt_hash = _check_stamp(receipt, "receipt_sha256")
    if (
        receipt_hash != marker
        or receipt.get("schema") != RECEIPT_SCHEMA
        or receipt.get("record_order") != 2
        or receipt.get("commitment_sha256") != commitment_hash
        or receipt.get("validation_sha256") != digest(encoded(receipt.get("validation")))
    ):
        raise ValueError("first result not bound to journal commitment")
    return commitment, receipt


def create_commitment(db_path: Path, manifest_path: Path, *, sealed_training: dict | None = None) -> dict:
    """Preflight and persist the canonical commitment, with no simulation."""
    prepared = prepare_validation(Path(manifest_path))
    db_path = _check_db_path(db_path, manifest_path, prepared)
    expected = _expected_commitment(prepared, sealed_training)
    body = encoded(expected)
    if len(body) > MAX_COMMITMENT_BYTES:
        raise ValueError("commitment exceeds bounded record size")
    with _transaction(db_path, write=True, create=True) as conn:
        current, _ = _load(conn, allow_empty=True)
        if current is None:
            conn.execute("INSERT INTO external_commitment VALUES(1, ?, NULL)", (body,))
        elif current != expected:
            raise ValueError("journal already bound to another external commitment")
    return expected


def read_commitment(db_path: Path) -> dict:
    """Read the committed manifest and its digest (not external proof)."""
    with _transaction(db_path, write=False) as conn:
        commitment, _ = _load(conn)
        return commitment


def read_first_result(db_path: Path, commitment_sha256: str) -> dict | None:
    """Read the original receipt, if one exists, without recomputing outcomes."""
    expected = _sha(commitment_sha256)
    with _transaction(db_path, write=False) as conn:
        commitment, receipt = _load(conn)
        if commitment["commitment_sha256"] != expected:
            raise ValueError("journal commitment SHA-256 mismatch")
        return receipt


def evaluate_commitment(
    db_path: Path, manifest_path: Path, commitment_sha256: str, *, sealed_training: dict | None = None
) -> dict:
    """Verify all frozen inputs, then calculate and atomically store exactly one result.

    Subsequent identical calls return the original persisted receipt without
    another calculation. Independent replay is explicit via verify_commitment.
    """
    expected_hash = _sha(commitment_sha256)
    prepared = prepare_validation(Path(manifest_path))
    db_path = _check_db_path(db_path, manifest_path, prepared)
    expected = _expected_commitment(prepared, sealed_training)
    with _transaction(db_path, write=True) as conn:
        commitment, receipt = _load(conn)
        if commitment != expected or commitment["commitment_sha256"] != expected_hash:
            raise ValueError("external pane, hypothesis, method, or commitment SHA-256 mismatch")
        if receipt is not None:
            return receipt
        # The commitment row is from a previous durable transaction. The
        # write lock serializes first calculations, and rollback leaves no
        # partial receipt if the computation fails or the process crashes.
        report = validation_report_prepared(prepared)
        receipt = _expected_receipt(commitment, report)
        body = encoded(receipt)
        if len(body) > MAX_RECEIPT_BYTES:
            raise ValueError("first result exceeds bounded record size")
        conn.execute("INSERT INTO external_first_result VALUES (1, ?)", (body,))
        conn.execute("UPDATE external_commitment SET first_result_sha256=? WHERE id=1", (receipt["receipt_sha256"],))
    return receipt


def verify_commitment(
    db_path: Path, manifest_path: Path, commitment_sha256: str, *, sealed_training: dict | None = None
) -> bool:
    """Recompute and compare the entire first result. Never append or replace it."""
    try:
        expected_hash = _sha(commitment_sha256)
        prepared = prepare_validation(Path(manifest_path))
        db_path = _check_db_path(db_path, manifest_path, prepared)
        expected = _expected_commitment(prepared, sealed_training)
        with _transaction(db_path, write=False) as conn:
            commitment, receipt = _load(conn)
            if commitment != expected or commitment["commitment_sha256"] != expected_hash or receipt is None:
                return False
            replay = _expected_receipt(commitment, validation_report_prepared(prepared))
            return encoded(replay) == encoded(receipt)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        return False
