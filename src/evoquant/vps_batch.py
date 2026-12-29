"""Finite local SQLite job journal for deterministic VPS studies and fill audits only."""

from __future__ import annotations

import math
import os
import re
import sqlite3
import tempfile
from pathlib import Path, PurePosixPath

from .report import digest, encoded
from .vps_bridge import (
    AUDIT_SCHEMA,
    INPUT_LIMIT,
    SPOT_SCHEMA,
    _bytes,
    _json,
    audit_result_bytes,
    spot_result_bytes,
)

MANIFEST_SCHEMA = "evoquant.vps-batch/1"
STATUS_SCHEMA = "evoquant.vps-batch-status/1"
TASK_SCHEMA = "evoquant.vps-batch-task/1"
APPLICATION_ID = 0x45565042
MAX_TASKS = 16
BATCH_INPUT_LIMIT = 64 * 1024 * 1024
TASK_RESULT_LIMIT = 8 * 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


def _hash(obj):
    return digest(encoded(obj))


def _contained(root, value, *, directory=False):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("use nonempty relative POSIX input paths")
    rel = PurePosixPath(value)
    if rel.is_absolute() or any(x in {"..", "."} for x in rel.parts) or not rel.parts:
        raise ValueError("input path must remain in manifest directory")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("symlink batch inputs are unsupported")
    if directory and not path.is_dir():
        raise ValueError("capture directory is missing")
    return path


def _freeze(manifest_path):
    raw = _bytes(manifest_path, 65536)
    manifest = _json(raw)
    if type(manifest) is not dict or set(manifest) != {"schema", "tasks"} or manifest["schema"] != MANIFEST_SCHEMA:
        raise ValueError("invalid VPS batch manifest")
    tasks = manifest["tasks"]
    if type(tasks) is not list or not 1 <= len(tasks) <= MAX_TASKS:
        raise ValueError("batch requires 1..16 tasks")
    root = manifest_path.parent.resolve()
    frozen, ids, identities = [], set(), set()
    total = 0
    for task in tasks:
        if type(task) is not dict:
            raise ValueError("task must be an object")
        task_id, kind = task.get("id"), task.get("kind")
        if not isinstance(task_id, str) or not ID_RE.fullmatch(task_id) or task_id in ids:
            raise ValueError("invalid or duplicate task id")
        ids.add(task_id)
        files, settings = {}, {}

        def add(role, path, limit=INPUT_LIMIT, target=files):
            nonlocal total
            blob = _bytes(path, min(limit, max(0, BATCH_INPUT_LIMIT - total)))
            if not blob:
                raise ValueError("empty task input")
            total += len(blob)
            target[role] = blob

        def read(role, limit=INPUT_LIMIT, spec=task, add_file=add):
            add_file(role, _contained(root, spec[role]), limit)

        if kind == "spot":
            required = {"id", "kind", "history", "plan"}
            optional = {"receipt", "capture_dir"}
            if not required <= set(task) <= required | optional or ("receipt" in task) != ("capture_dir" in task):
                raise ValueError("invalid spot task fields")
            read("history")
            read("plan", 65536)
            if "receipt" in task:
                read("receipt", 2 * 1024 * 1024)
                directory = _contained(root, task["capture_dir"], directory=True)
                receipt = _json(files["receipt"])
                pages = receipt.get("pages") if type(receipt) is dict else None
                if type(pages) is not list or not 1 <= len(pages) <= 2048:
                    raise ValueError("invalid capture page list")
                names = set()
                for page in pages:
                    name = page["filename"]
                    if (
                        not isinstance(name, str)
                        or name in {"", ".", ".."}
                        or PurePosixPath(name).name != name
                        or "\\" in name
                        or ":" in name
                        or name in names
                    ):
                        raise ValueError("invalid/repeated capture filename")
                    names.add(name)
                    add("capture:" + name, _contained(directory, name), 1_000_000)
        elif kind == "audit":
            required = {"id", "kind", "fills", "contracts"}
            optional = {"provenance", "initial_equity"}
            if not required <= set(task) <= required | optional:
                raise ValueError("invalid audit task fields")
            read("fills")
            read("contracts", 2 * 1024 * 1024)
            if "provenance" in task:
                read("provenance", 8 * 1024 * 1024)
            initial = task.get("initial_equity")
            if initial is not None:
                if isinstance(initial, bool) or not math.isfinite(float(initial)) or float(initial) <= 0:
                    raise ValueError("invalid starting equity")
                initial = float(initial)
            settings["initial_equity"] = initial
        else:
            raise ValueError("only offline spot and audit tasks supported")
        descriptor = {
            "schema": TASK_SCHEMA,
            "kind": kind,
            "report_schema": SPOT_SCHEMA if kind == "spot" else AUDIT_SCHEMA,
            "settings": settings,
            "inputs": {name: digest(blob) for name, blob in sorted(files.items())},
        }
        identity = _hash(descriptor)
        if identity in identities:
            raise ValueError("duplicate task inputs/configuration")
        identities.add(identity)
        frozen.append((task_id, descriptor, identity, files))
    commitment = {
        "schema": MANIFEST_SCHEMA,
        "manifest_sha256": digest(raw),
        "tasks": [{"id": t[0], "task_sha256": t[2]} for t in frozen],
    }
    return frozen, commitment


def _connect(db_path):
    path = Path(db_path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("batch journal must be an existing regular file")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _open(db_path):
    db = _connect(db_path)
    try:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a VPS batch journal")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported journal version")
    except BaseException:
        db.close()
        raise
    return db


def create_batch(manifest_path, db_path):
    frozen, commitment = _freeze(Path(manifest_path))
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    db = None
    initialized = False
    try:
        db = _connect(path)
        # One durable commit includes the immutable descriptor and every input byte.
        db.executescript(
            """
            BEGIN IMMEDIATE;
            PRAGMA user_version=1;
            CREATE TABLE batch (singleton INTEGER PRIMARY KEY CHECK(singleton=1), commitment BLOB NOT NULL,
                                sha256 TEXT NOT NULL);
            CREATE TABLE tasks (id TEXT PRIMARY KEY, position INTEGER NOT NULL UNIQUE,
                descriptor BLOB NOT NULL, sha256 TEXT NOT NULL UNIQUE, state TEXT NOT NULL
                CHECK(state IN ('pending','completed','failed')), result BLOB, result_sha256 TEXT, error BLOB, error_sha256 TEXT,
                CHECK((state='pending' AND result IS NULL AND result_sha256 IS NULL AND error IS NULL AND error_sha256 IS NULL)
                   OR (state='completed' AND result IS NOT NULL AND result_sha256 IS NOT NULL AND error IS NULL AND error_sha256 IS NULL)
                   OR (state='failed' AND result IS NULL AND result_sha256 IS NULL AND error IS NOT NULL AND error_sha256 IS NOT NULL)));
            CREATE TABLE inputs (task_id TEXT NOT NULL REFERENCES tasks(id), role TEXT NOT NULL,
                                 raw BLOB NOT NULL, PRIMARY KEY(task_id,role));
            """
        )
        # Derive the marker in Python, rather than relying on a duplicated numeric literal.
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("INSERT INTO batch VALUES(1,?,?)", (encoded(commitment), _hash(commitment)))
        for position, (task_id, desc, identity, files) in enumerate(frozen):
            db.execute(
                "INSERT INTO tasks VALUES(?,?,?,?, 'pending',NULL,NULL,NULL,NULL)",
                (task_id, position, encoded(desc), identity),
            )
            db.executemany("INSERT INTO inputs VALUES(?,?,?)", [(task_id, role, raw) for role, raw in files.items()])
        db.execute("COMMIT")
        initialized = True
    except BaseException:
        if db is not None and db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        if db is not None:
            db.close()
        if not initialized:
            path.unlink(missing_ok=True)
    return batch_status(path)


def _records(db):
    meta = db.execute("SELECT commitment,sha256 FROM batch WHERE singleton=1").fetchone()
    if meta is None:
        raise ValueError("missing batch commitment")
    commit = _json(meta["commitment"])
    if _hash(commit) != meta["sha256"] or commit.get("schema") != MANIFEST_SCHEMA:
        raise ValueError("batch commitment digest mismatch")
    rows = db.execute("SELECT * FROM tasks ORDER BY position").fetchall()
    if not 1 <= len(rows) <= MAX_TASKS or commit["tasks"] != [
        {"id": row["id"], "task_sha256": row["sha256"]} for row in rows
    ]:
        raise ValueError("batch task manifest mismatch")
    tasks = []
    for row in rows:
        desc = _json(row["descriptor"])
        if desc.get("schema") != TASK_SCHEMA or _hash(desc) != row["sha256"]:
            raise ValueError("task descriptor digest mismatch")
        if row["state"] == "completed" and (
            len(row["result"]) > TASK_RESULT_LIMIT or digest(row["result"]) != row["result_sha256"]
        ):
            raise ValueError("stored result digest mismatch")
        if row["state"] == "failed" and digest(row["error"]) != row["error_sha256"]:
            raise ValueError("stored failure digest mismatch")
        _inputs(db, row["id"], desc)
        tasks.append((row, desc))
    return meta["sha256"], tasks


def _status(db):
    batch_sha, rows = _records(db)
    counts = dict.fromkeys(("pending", "completed", "failed"), 0)
    tasks = []
    for row, desc in rows:
        state = row["state"]
        counts[state] += 1
        tasks.append(
            {
                "id": row["id"],
                "kind": desc["kind"],
                "state": state,
                "task_sha256": row["sha256"],
                "result_sha256": row["result_sha256"],
                "error": _json(row["error"]) if row["error"] is not None else None,
            }
        )
    return {
        "schema": STATUS_SCHEMA,
        "batch_sha256": batch_sha,
        "total": len(rows),
        "counts": counts,
        "tasks": tasks,
        "automatic_deployment": False,
        "model_calls": 0,
    }


def batch_status(db_path):
    db = _open(db_path)
    try:
        db.execute("BEGIN")
        return _status(db)
    finally:
        db.close()


def _inputs(db, task_id, descriptor):
    parts = db.execute("SELECT role,raw FROM inputs WHERE task_id=?", (task_id,)).fetchall()
    total = sum(len(r["raw"]) for r in parts)
    if total > BATCH_INPUT_LIMIT:
        raise ValueError("frozen input bound exceeded")
    files = {r["role"]: r["raw"] for r in parts}
    if {k: digest(v) for k, v in files.items()} != descriptor["inputs"]:
        raise ValueError("frozen task input digest mismatch")
    return files


def _execute(descriptor, files):
    if descriptor["kind"] == "spot":
        if "receipt" not in files:
            return spot_result_bytes(files["history"], files["plan"], schema=descriptor["report_schema"])
        # Temporary local pages are reconstructed only from frozen bytes; no external source is fetched.
        with tempfile.TemporaryDirectory(prefix="evoquant-vps-capture-") as temp:
            path = Path(temp)
            for role, raw in files.items():
                if role.startswith("capture:"):
                    name = role.removeprefix("capture:")
                    target = _contained(path, name)
                    if target.parent != path:
                        raise ValueError("invalid frozen page name")
                    target.write_bytes(raw)
            return spot_result_bytes(
                files["history"], files["plan"], files["receipt"], path, schema=descriptor["report_schema"]
            )
    if descriptor["kind"] == "audit":
        if descriptor["report_schema"] != AUDIT_SCHEMA:
            raise ValueError("unsupported frozen audit report contract")
        return audit_result_bytes(
            files["fills"], files["contracts"], files.get("provenance"), descriptor["settings"]["initial_equity"]
        )
    raise ValueError("invalid frozen task kind")


def run_batch(db_path, max_tasks=1):
    if type(max_tasks) is not int or not 1 <= max_tasks <= MAX_TASKS:
        raise ValueError("max_tasks must be an integer in 1..16")
    db = _open(db_path)
    try:
        for _ in range(max_tasks):
            # Serialize local workers across calculation and commit. SIGINT / process loss rolls back
            # this one task; already committed results remain and will not be recalculated.
            db.execute("BEGIN IMMEDIATE")
            try:
                _, rows = _records(db)
                next_task = next(((row, desc) for row, desc in rows if row["state"] == "pending"), None)
                if next_task is None:
                    db.execute("ROLLBACK")
                    break
                row, desc = next_task
                # Integrity failures are not job failures: refuse the journal and leave it unchanged.
                files = _inputs(db, row["id"], desc)
                try:
                    raw = encoded(_execute(desc, files))
                    if len(raw) > TASK_RESULT_LIMIT:
                        raise ValueError("task result exceeds 8 MiB verification bound")
                except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError) as exc:
                    error = encoded({"type": type(exc).__name__, "message": str(exc)[:500]})
                    db.execute(
                        "UPDATE tasks SET state='failed',error=?,error_sha256=? WHERE id=?",
                        (error, digest(error), row["id"]),
                    )
                else:
                    db.execute(
                        "UPDATE tasks SET state='completed',result=?,result_sha256=? WHERE id=?",
                        (raw, digest(raw), row["id"]),
                    )
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        db.execute("BEGIN")
        return _status(db)
    finally:
        db.close()


def export_result(db_path, task_id, out):
    db = _open(db_path)
    try:
        db.execute("BEGIN")
        _, rows = _records(db)
        row = next((r for r, _ in rows if r["id"] == task_id), None)
        if row is None or row["state"] != "completed":
            raise ValueError("task must be completed before export")
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(row["result"])
        return {"id": task_id, "report": str(target), "result_sha256": row["result_sha256"]}
    finally:
        db.close()
