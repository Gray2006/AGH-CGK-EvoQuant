"""Single-owner online research service. No brokerage connection or live orders."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import unquote
from uuid import uuid4

from . import __version__
from .live_data import QuoteTransportError
from .market_audit_ui import HISTORICAL, MINUTE_FEED, SNAPSHOT, file_limit
from .online_quotes import classify, fetch_minute, ticker
from .report import digest, encoded
from .session_clock import SessionClock
from .studio2_tools import ACTIONS, LocalTools, visible_result

ID = re.compile(r"[a-f0-9]{32}")
MAX_FILE = 160 << 20
MAX_UPLOADS = 256
MAX_UPLOAD_BYTES = 1 << 30
MAX_JOBS = 8
MAX_RESULT = 2 << 20
MAX_REQUEST = 256 << 10
MAX_TOTAL_JOBS = 512
RECOVERABLE_ACTIONS = frozenset({HISTORICAL, SNAPSHOT})
MAX_RESUMES = 3
# Explicitly reviewed local research operations only. Desktop update, account,
# and external-network actions are not implicitly available to the online host.
ONLINE_ACTIONS = frozenset(
    {
        "preview",
        "backtest",
        "rolling",
        "export-fills",
        "strategy-one",
        "strategy-grid",
        "strategy-robust",
        "strategy-family",
        "strategy-evolution",
        "strategy-learning",
        "archive-strategy-learning",
        "market-scan",
        HISTORICAL,
        SNAPSHOT,
        MINUTE_FEED,
        "mining",
        "learn",
        "learn-family",
        "decision-study",
        "decision-learn",
        "portfolio",
        "portfolio-study",
        "portfolio-shock",
        "transfer",
        "learn-transfer",
        "replay",
    }
)
MARKER = "evoquant.online-workspace/1"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43,128}")


def initialize(path: Path):
    """Create a dedicated, private workspace; never reuse an existing desktop tree."""
    path = Path(path).absolute()
    if path.parent.resolve() != path.parent or path.is_symlink():
        raise ValueError("workspace parent must be an actual local directory")
    path.mkdir(mode=0o700, parents=False, exist_ok=False)
    (path / "workspace.txt").write_text(MARKER, encoding="utf-8")
    (path / "data").mkdir(mode=0o700)
    (path / "research").mkdir(mode=0o700)
    fd = os.open(path / "owner.token", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secrets.token_urlsafe(48) + "\n")
    with closing(sqlite3.connect(path / "online.sqlite")) as db:
        db.executescript(
            "CREATE TABLE uploads (id TEXT PRIMARY KEY, action TEXT, field TEXT, chosen TEXT, "
            "manifest TEXT, bytes INTEGER, created INTEGER);"
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, request_id TEXT UNIQUE, payload TEXT NOT NULL, "
            "status TEXT NOT NULL, created INTEGER, updated INTEGER, result TEXT, error TEXT, artifact TEXT);"
            "CREATE TABLE quotes (symbol TEXT PRIMARY KEY, payload TEXT, attempted INTEGER, error TEXT);"
            "CREATE TABLE gate (id INTEGER PRIMARY KEY CHECK(id=1), until_ms INTEGER NOT NULL);"
            "CREATE TABLE recoverable_jobs (job_id TEXT PRIMARY KEY, payload_sha TEXT NOT NULL, attempts INTEGER NOT NULL);"
            "INSERT INTO gate VALUES (1,0);"
        )
        db.commit()


def now_ms():
    return time.time_ns() // 1_000_000


def _safe_parts(value):
    if not isinstance(value, str) or not value or len(value) > 400 or any(c in value for c in ("\\", "\x00", ":")):
        raise ValueError("invalid input file name")
    path = PurePosixPath(value)
    parts = value.rstrip("/").split("/")
    if path.is_absolute() or any(p in {"", ".", ".."} or p.endswith((" ", ".")) for p in parts):
        raise ValueError("invalid relative input path")
    if any(
        len(p) > 120
        or any(ord(c) < 32 or c in '<>"|?*' for c in p)
        or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", p, re.IGNORECASE)
        for p in parts
    ):
        raise ValueError("invalid file name")
    return parts


def _hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest(root):
    if root.is_symlink() or not root.is_dir() or root.resolve() != root.absolute():
        raise ValueError("invalid upload root")
    result = {}
    for p in root.rglob("*"):
        if p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
            raise ValueError("upload directory redirected")
        if p.is_file():
            result[p.relative_to(root).as_posix()] = [p.stat().st_size, _hash_file(p)]
    return dict(sorted(result.items()))


def _extract(raw, root, limit):
    names, total = set(), 0
    with zipfile.ZipFile(raw) as z:
        members = z.infolist()
        if not 1 <= len(members) <= 512:
            raise ValueError("ZIP entry limit exceeded")
        for member in members:
            parts = _safe_parts(member.filename)
            key = "/".join(parts).casefold()
            if key in names:
                raise ValueError("duplicate or conflicting ZIP name")
            names.add(key)
            mode = (member.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError("unsupported ZIP entry type")
            total += member.file_size
            if total > limit:
                raise ValueError("ZIP unpacked size limit exceeded")
            target = root.joinpath(*parts)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(member) as source, target.open("xb") as dest:
                    written = 0
                    for chunk in iter(lambda: source.read(1 << 20), b""):
                        written += len(chunk)
                        if written > member.file_size:
                            raise ValueError("ZIP declared size differs")
                        dest.write(chunk)
                    if written != member.file_size:
                        raise ValueError("ZIP declared size differs")
    if not total:
        raise ValueError("empty upload")


def _resolve_upload(root, tools, action, field, ident):
    if type(ident) is not str or not ID.fullmatch(ident):
        raise ValueError("input requires an upload identifier, never a path")
    with closing(sqlite3.connect(root / "online.sqlite", timeout=10)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM uploads WHERE id=?", (ident,)).fetchone()
    if row is None or (row["action"], row["field"]) != (action, field):
        raise ValueError("upload not authorized for this action and field")
    folder = root / "data" / ident
    if _manifest(folder) != json.loads(row["manifest"]):
        raise ValueError("uploaded input changed")
    selected = folder if row["chosen"] == "." else folder.joinpath(*_safe_parts(row["chosen"]))
    return tools._register_selection(action, field, selected)["token"]


def _artifact_info(root, output):
    raw = output.get("path") if isinstance(output, dict) else None
    if not isinstance(raw, Path):
        return None
    path = (
        raw if raw.is_file() else next((raw / n for n in ("report.json", "results.json") if (raw / n).is_file()), None)
    )
    if (
        path is None
        or path.is_symlink()
        or not path.resolve().is_relative_to(root / "research")
        or path.suffix not in {".json", ".csv"}
        or path.stat().st_size > MAX_FILE
    ):
        return None
    return {
        "path": path.resolve().relative_to(root).as_posix(),
        "sha256": _hash_file(path),
        "size": path.stat().st_size,
    }


def _exclusive_lock(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("invalid service lock")
    f = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            if f.read(1) == b"":
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise ValueError("online workspace or research worker already in use") from None
    return f


def _research_receipt(output, artifact):
    if not isinstance(output, dict):
        return {"engine_report_id": None, "data_as_of_session": None, "verified_replay": False, "artifact_sha256": None}
    report = output.get("report", {}) if isinstance(output, dict) else {}
    result = output.get("results") or (report.get("results") if isinstance(report, dict) else None)
    days = []
    if isinstance(result, dict):
        for value in result.values():
            if isinstance(value, dict) and isinstance(value.get("curve"), list) and value["curve"]:
                day = value["curve"][-1].get("date")
                if isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    days.append(day)
    if isinstance(report, dict) and isinstance(report.get("folds"), list):
        for fold in report["folds"]:
            if isinstance(fold, dict):
                day = fold.get("evaluate_through")
                if isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    days.append(day)
    day = report.get("session") if isinstance(report, dict) else None
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        day = max(days) if days else None
    path = output.get("path") if isinstance(output, dict) else None
    return {
        "engine_report_id": output.get("study_report_id")
        or (path.name if isinstance(path, Path) and artifact else None),
        "data_as_of_session": day,
        "data_as_of_timestamp": report.get("as_of")
        if isinstance(report, dict)
        and isinstance(report.get("as_of"), str)
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", report["as_of"])
        else None,
        "source": output.get("source") if isinstance(output, dict) else None,
        "verified_replay": isinstance(output, dict) and output.get("verified") is True,
        "artifact_sha256": artifact["sha256"] if artifact else None,
        "live_market_prediction": False,
    }


def _execute_worker(root, request):
    # CLI bridge temporarily redirects Python stdout/stderr. Isolate that global state
    # in a subprocess so HTTP server logs and concurrent responses cannot corrupt it.
    lock = _exclusive_lock(root / "worker.lock")
    try:
        action, values = request["action"], request["values"]
        if action not in ONLINE_ACTIONS or type(values) is not dict:
            raise ValueError("operation not enabled in the online gateway")
        tools = LocalTools(root / "research")
        resolved = {}
        for f in ACTIONS[action].fields:
            if f.key in values:
                v = values[f.key]
                if v and f.kind in {"file", "folder"}:
                    v = _resolve_upload(root, tools, action, f.key, v)
                resolved[f.key] = v
        recoverable_id = request.get("recoverable_job_id")
        if recoverable_id is not None and (
            action not in RECOVERABLE_ACTIONS or not isinstance(recoverable_id, str) or not ID.fullmatch(recoverable_id)
        ):
            raise ValueError("invalid recoverable worker contract")
        output = tools.execute(action, resolved, recoverable_id=recoverable_id)
        artifact = _artifact_info(root, output)
        data = visible_result(output)
        receipt = _research_receipt(output, artifact)
        data["receipt"] = receipt
        if len(encoded(data)) > MAX_RESULT:
            data = {"notice": "result exceeds display budget; consult engine artifact", "receipt": receipt}
        return {"ok": True, "result": data, "artifact": artifact}
    finally:
        lock.close()


class Online:
    def __init__(self, path, *, enable_sina=False, minute_fetch=fetch_minute, clock=now_ms, session_calendar=None):
        if session_calendar is not None and (
            not isinstance(session_calendar, SessionClock) or session_calendar.market != "CN_A"
        ):
            raise ValueError("the A-share quote page requires an explicit CN_A session calendar")
        self.session_calendar = session_calendar
        local = Path(path).absolute()
        self.root = local.resolve()
        if local != self.root or not self.root.is_dir():
            raise ValueError("initialize an actual dedicated online workspace first")
        for name in ("workspace.txt", "owner.token", "online.sqlite"):
            item = self.root / name
            if item.is_symlink() or not item.is_file() or item.resolve().parent != self.root:
                raise ValueError("invalid online workspace metadata")
        for name in ("data", "research"):
            item = self.root / name
            if item.is_symlink() or not item.is_dir() or item.resolve().parent != self.root:
                raise ValueError("invalid online workspace directory")
        if (self.root / "workspace.txt").read_text(encoding="utf-8") != MARKER:
            raise ValueError("initialize a dedicated online workspace first")
        self.token = (self.root / "owner.token").read_text(encoding="ascii").strip()
        if not TOKEN.fullmatch(self.token):
            raise ValueError("valid owner token required")
        self.lockfile = _exclusive_lock(self.root / "service.lock")
        try:
            # Refuse to start a second service while an orphan research subprocess is still active.
            _exclusive_lock(self.root / "worker.lock").close()
        except BaseException:
            self.lockfile.close()
            raise
        self.enable_sina, self.fetch, self.clock = enable_sina, minute_fetch, clock
        self.guard = threading.RLock()
        self.tools = LocalTools(self.root / "research")
        try:
            with self.db() as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS recoverable_jobs (job_id TEXT PRIMARY KEY, payload_sha TEXT NOT NULL, attempts INTEGER NOT NULL)"
                )
                db.execute(
                    "UPDATE jobs SET status='interrupted',updated=?,error=? WHERE status IN ('queued','running')",
                    (
                        self.clock(),
                        "Server restarted; only registered read-only jobs may be explicitly resumed; inspect other prior effects.",
                    ),
                )
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="evoquant-owned-job")
        except BaseException:
            self.lockfile.close()
            raise

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / "online.sqlite", timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def close(self):
        try:
            self.executor.shutdown(wait=True, cancel_futures=False)
        finally:
            self.lockfile.close()

    def authorize(self, header):
        return isinstance(header, str) and hmac.compare_digest(header, "Bearer " + self.token)

    def specs(self):
        with self.guard:
            # All existing desktop tools remain exposed through their declared schema,
            # never through a generic CLI command or host path interface.
            return {
                "version": __version__,
                "actions": {k: v for k, v in self.tools.specs().items() if k in ONLINE_ACTIONS},
                "runs": self.tools.runs(),
                "quote_provider_enabled": self.enable_sina,
                "session_calendar_configured": self.session_calendar is not None,
                "desktop_only_actions": sorted(set(ACTIONS) - ONLINE_ACTIONS),
                "scope": "single-owner research only",
            }

    def upload(self, action, field, raw, filename, entry=None):
        if action not in ONLINE_ACTIONS:
            raise ValueError("operation not enabled in the online gateway")
        f = self.tools._field(action, field)
        if f.kind not in {"file", "folder"}:
            raise ValueError("field cannot accept a file")
        limit = file_limit(action, field)
        filename = unquote(filename, errors="strict")
        if len(_safe_parts(filename)) != 1 or raw.stat().st_size > limit:
            raise ValueError("invalid upload input")
        ident = uuid4().hex
        root = self.root / "data" / ident
        root.mkdir(mode=0o700)
        try:
            if filename.lower().endswith(".zip"):
                _extract(raw, root, limit)
                if f.kind == "folder":
                    if entry:
                        raise ValueError("folder bundle cannot select an entry")
                    selected = root
                else:
                    if not entry:
                        raise ValueError("ZIP file field requires an explicit entry")
                    selected = root.joinpath(*_safe_parts(unquote(entry, errors="strict")))
            else:
                if f.kind == "folder" or entry:
                    raise ValueError("folder requires ZIP; raw file cannot select an entry")
                selected = root / filename
                with selected.open("xb") as fobj, raw.open("rb") as source:
                    for part in iter(lambda: source.read(1 << 20), b""):
                        fobj.write(part)
            if f.kind == "file" and (not selected.is_file() or selected.suffix.lower() not in f.extensions):
                raise ValueError("wrong input type")
            manifest = _manifest(root)
            if not manifest:
                raise ValueError("empty upload")
            size = sum(v[0] for v in manifest.values())
            chosen = selected.relative_to(root).as_posix()
            with self.guard, self.db() as db:
                count, used = db.execute("SELECT COUNT(*),COALESCE(SUM(bytes),0) FROM uploads").fetchone()
                if count >= MAX_UPLOADS or used + size > MAX_UPLOAD_BYTES:
                    raise ValueError("workspace upload quota exhausted")
                db.execute(
                    "INSERT INTO uploads VALUES(?,?,?,?,?,?,?)",
                    (ident, action, field, chosen, encoded(manifest).decode(), size, self.clock()),
                )
            return {
                "id": ident,
                "name": selected.name if f.kind == "file" else filename,
                "files": len(manifest),
                "bytes": size,
                "manifest_sha256": digest(encoded(manifest)),
            }
        except BaseException:
            import shutil

            shutil.rmtree(root, ignore_errors=True)
            raise

    def submit(self, request_id, action, values):
        if (
            type(request_id) is not str
            or not ID.fullmatch(request_id)
            or type(action) is not str
            or action not in ONLINE_ACTIONS
            or type(values) is not dict
        ):
            raise ValueError("invalid request id, desktop action or form")
        fields = {f.key: f for f in ACTIONS[action].fields}
        if set(values) - fields.keys() or any(type(v) is not str or len(v) > 16384 for v in values.values()):
            raise ValueError("invalid form fields")
        # Check role binding now; verify file bytes at execution. No arbitrary path values.
        for key, value in values.items():
            if value and fields[key].kind in {"file", "folder"}:
                if not ID.fullmatch(value):
                    raise ValueError("input requires upload identifier")
                with self.db() as db:
                    row = db.execute("SELECT action,field FROM uploads WHERE id=?", (value,)).fetchone()
                if row is None or tuple(row) != (action, key):
                    raise ValueError("upload role mismatch")
        payload = encoded({"action": action, "values": values}).decode()
        with self.guard, self.db() as db:
            previous = db.execute("SELECT id,payload FROM jobs WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous["payload"] != payload:
                    raise ValueError("request identifier already bound to different input")
                return previous["id"]
            if db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] >= MAX_TOTAL_JOBS:
                raise ValueError("workspace job history limit reached; archive locally before creating a new workspace")
            count = db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            if count >= MAX_JOBS:
                raise ValueError("job queue full, wait for a result")
            ident = uuid4().hex
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)",
                (ident, request_id, payload, "queued", self.clock(), self.clock(), None, None, None),
            )
            if action in RECOVERABLE_ACTIONS:
                db.execute("INSERT INTO recoverable_jobs VALUES(?,?,0)", (ident, digest(payload.encode())))
        self.executor.submit(self._run, ident)
        return ident

    def resume(self, ident):
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            raise ValueError("invalid job identifier")
        with self.guard, self.db() as db:
            row = db.execute("SELECT payload,status FROM jobs WHERE id=?", (ident,)).fetchone()
            rec = db.execute("SELECT payload_sha,attempts FROM recoverable_jobs WHERE job_id=?", (ident,)).fetchone()
            if (
                row is None
                or rec is None
                or json.loads(row["payload"])["action"] not in RECOVERABLE_ACTIONS
                or rec["payload_sha"] != digest(row["payload"].encode())
            ):
                raise ValueError("job lacks an exact registered read-only recovery contract")
            if row["status"] in ("queued", "running", "succeeded"):
                return ident  # idempotent concurrent/repeated request, no new attempt
            if row["status"] != "interrupted" or not 0 <= rec["attempts"] < MAX_RESUMES:
                raise ValueError("job is not eligible for another interrupted retry")
            if db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= MAX_JOBS:
                raise ValueError("job queue full, wait for a result")
            db.execute("UPDATE recoverable_jobs SET attempts=attempts+1 WHERE job_id=?", (ident,))
            db.execute(
                "UPDATE jobs SET status='queued',updated=?,result=NULL,error=NULL,artifact=NULL WHERE id=?",
                (self.clock(), ident),
            )
        self.executor.submit(self._run, ident)
        return ident

    def _run(self, ident):
        with self.db() as db:
            row = db.execute("SELECT payload FROM jobs WHERE id=? AND status='queued'", (ident,)).fetchone()
            if row is None:
                return
            db.execute("UPDATE jobs SET status='running',updated=? WHERE id=?", (self.clock(), ident))
            rec = db.execute("SELECT payload_sha FROM recoverable_jobs WHERE job_id=?", (ident,)).fetchone()
        try:
            payload = json.loads(row["payload"])
            if rec is not None:
                if payload["action"] not in RECOVERABLE_ACTIONS or rec["payload_sha"] != digest(
                    row["payload"].encode()
                ):
                    raise ValueError("registered recovery payload changed")
                payload["recoverable_job_id"] = ident
            completed = subprocess.run(
                [sys.executable, "-m", "evoquant.online", "--worker", str(self.root)],
                input=encoded(payload),
                capture_output=True,
                timeout=3600,
                check=False,
            )
            if completed.returncode != 0 or len(completed.stdout) > MAX_RESULT + 65536:
                raise ValueError("isolated research worker failed; inspect local workspace")
            obj = json.loads(completed.stdout)
            if not obj.get("ok"):
                raise ValueError(obj.get("error", "research worker failed"))
            result = encoded(obj["result"])
            artifact = encoded(obj["artifact"]).decode() if obj["artifact"] else None
            status, error = "succeeded", None
        except Exception as exc:  # noqa: BLE001
            status, result, artifact = "failed", None, None
            error = str(exc).replace(str(self.root), "[workspace]")[:500]
        with self.db() as db:
            db.execute(
                "UPDATE jobs SET status=?,updated=?,result=?,error=?,artifact=? WHERE id=?",
                (status, self.clock(), result.decode() if result else None, error, artifact, ident),
            )

    def job(self, ident):
        if not ID.fullmatch(ident):
            raise ValueError("invalid job identifier")
        with self.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
            rec = db.execute("SELECT payload_sha,attempts FROM recoverable_jobs WHERE job_id=?", (ident,)).fetchone()
        if not row:
            raise ValueError("job not found")
        return {
            "id": ident,
            "request_id": row["request_id"],
            "status": row["status"],
            "action": json.loads(row["payload"])["action"],
            "created_ms": row["created"],
            "updated_ms": row["updated"],
            "error": row["error"],
            "result": json.loads(row["result"]) if row["result"] else None,
            "has_artifact": bool(row["artifact"]),
            "resume_attempts": rec["attempts"] if rec is not None else None,
            "resume_available": bool(
                rec is not None
                and row["status"] == "interrupted"
                and 0 <= rec["attempts"] < MAX_RESUMES
                and json.loads(row["payload"])["action"] in RECOVERABLE_ACTIONS
                and rec["payload_sha"] == digest(row["payload"].encode())
            ),
        }

    def jobs(self):
        with self.db() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM jobs ORDER BY created DESC LIMIT 50")]
        # Never return all detailed result payloads in the polling endpoint.
        return [{k: v for k, v in self.job(ident).items() if k != "result"} for ident in ids]

    def artifact(self, ident):
        if not ID.fullmatch(ident):
            raise ValueError("invalid job")
        with self.db() as db:
            row = db.execute("SELECT artifact FROM jobs WHERE id=? AND status='succeeded'", (ident,)).fetchone()
        if not row or not row[0]:
            raise ValueError("artifact unavailable")
        info = json.loads(row[0])
        path = self.root.joinpath(*_safe_parts(info["path"]))
        if (
            path.is_symlink()
            or not path.is_file()
            or not path.resolve().is_relative_to(self.root / "research")
            or (path.stat().st_size != info["size"] or _hash_file(path) != info["sha256"])
        ):
            raise ValueError("artifact changed")
        return path, info

    def quote(self, symbol, *, refresh=False):
        ticker(symbol)
        start = self.clock()
        permitted = False
        with self.guard, self.db() as db:
            row = db.execute("SELECT * FROM quotes WHERE symbol=?", (symbol,)).fetchone()
            if refresh and self.enable_sina and (not row or start >= row["attempted"] + 30_000):
                gate = db.execute("SELECT until_ms FROM gate WHERE id=1").fetchone()[0]
                if start >= gate:
                    db.execute("UPDATE gate SET until_ms=? WHERE id=1", (start + 30_000,))
                    db.execute(
                        "INSERT INTO quotes VALUES(?,NULL,?,NULL) ON CONFLICT(symbol) DO UPDATE SET attempted=?",
                        (symbol, start, start),
                    )
                    permitted = True
        if permitted:
            error, data, delay = None, None, 10_000
            try:
                data = self.fetch(symbol)
                if (
                    data["instrument"] != symbol
                    or data["provider"] != "sina_public_minute"
                    or type(data["source_time_ms"]) is not int
                    or data["source_time_ms"] > self.clock()
                ):
                    raise ValueError("source time/identity mismatch")
            except QuoteTransportError as exc:
                error, delay, data = exc.code, max(delay, exc.retry_ms), None
            except (ValueError, KeyError, TypeError, OSError):
                error, delay, data = "invalid_or_unavailable_response", 60_000, None
            finish = self.clock()
            with self.guard, self.db() as db:
                row = db.execute("SELECT payload FROM quotes WHERE symbol=?", (symbol,)).fetchone()
                prior = json.loads(row[0]) if row and row[0] else None
                if data and prior and data["source_time_ms"] < prior["source_time_ms"]:
                    error, data = "provider_timestamp_regressed", None
                db.execute(
                    "UPDATE quotes SET payload=COALESCE(?,payload),error=? WHERE symbol=?",
                    (encoded(data).decode() if data else None, error, symbol),
                )
                db.execute("UPDATE gate SET until_ms=? WHERE id=1", (max(start, finish) + delay,))
        with self.db() as db:
            row = db.execute("SELECT * FROM quotes WHERE symbol=?", (symbol,)).fetchone()
        return self._quote_view(symbol, row, self.clock(), refreshed=permitted)

    def _quote_view(self, symbol, row, current, *, refreshed=False):
        observed = json.loads(row["payload"]) if row and row["payload"] else None
        result = {
            "symbol": symbol,
            "enabled": self.enable_sina,
            "kind": "minute_snapshot",
            "observation": observed,
            "freshness": classify(observed, current),
            "age_ms": current - observed["source_time_ms"] if observed else None,
            "provider_error": row["error"] if row else None,
            "refresh_performed": refreshed,
            "not_tick_realtime": True,
            "full_market_live": False,
        }
        if self.session_calendar is not None:
            as_of = datetime.fromtimestamp(current / 1000, UTC)
            source = datetime.fromtimestamp(observed["source_time_ms"] / 1000, UTC) if observed else None
            result["session_clock"] = self.session_calendar.assess(as_of, source)
        return result


    def quote_watchlist(self, symbols):
        """One cached snapshot, no polling or rate-limit bypass; preserve caller order."""
        if (type(symbols) is not list or not 1 <= len(symbols) <= 200
                or any(type(symbol) is not str for symbol in symbols)
                or len(set(symbols)) != len(symbols)):
            raise ValueError("watchlist must contain 1..200 unique A-share codes")
        for symbol in symbols:
            ticker(symbol)
        placeholders = ",".join("?" for _ in symbols)
        with self.db() as db:
            rows = {row["symbol"]:row for row in db.execute(
                f"SELECT * FROM quotes WHERE symbol IN ({placeholders})", symbols)}
        current = self.clock()
        results = [self._quote_view(symbol, rows.get(symbol), current) for symbol in symbols]
        counts = {}
        for result in results:
            key = result["freshness"]
            counts[key] = counts.get(key, 0) + 1
        return {"schema":"evoquant.cached-minute-watchlist/1","captured_ms":current,
                "requested":len(symbols),"freshness_counts":counts,"results":results,
                "network_calls":0,"full_market_live":False,"not_tick_realtime":True}


def create_app(path: Path, *, enable_sina=False, minute_fetch=fetch_minute, clock=now_ms, session_calendar=None):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, Response

    service = Online(
        path, enable_sina=enable_sina, minute_fetch=minute_fetch, clock=clock, session_calendar=session_calendar
    )
    # FastAPI resolves deferred annotations in module globals.
    globals()["Request"] = Request
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await asyncio.to_thread(service.close)

    app = FastAPI(title="EvoQuant Online", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = service
    upload_slots = asyncio.Semaphore(2)
    shell = files("evoquant").joinpath("online_app")

    def require(req):
        if not service.authorize(req.headers.get("authorization")):
            raise HTTPException(401, "Owner token required")

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
            raise HTTPException(400, str(exc).replace(str(service.root), "[workspace]")[:300]) from None

    @app.middleware("http")
    async def security_headers(request, next_call):
        response = await next_call(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        )
        return response

    @app.get("/")
    def index():
        return Response(shell.joinpath("index.html").read_bytes(), media_type="text/html")

    @app.get("/static/{name}")
    def static(name: str):
        mime = {
            "app.js": "application/javascript",
            "style.css": "text/css",
            "manifest.webmanifest": "application/manifest+json",
            "icon-192.png": "image/png",
            "icon-512.png": "image/png",
        }
        if name not in mime:
            raise HTTPException(404)
        item = files("evoquant").joinpath("mobile_app", name) if name.endswith(".png") else shell.joinpath(name)
        return Response(item.read_bytes(), media_type=mime[name])

    @app.get("/api/v1/catalog")
    def catalog(request: Request):
        require(request)
        return call(service.specs)

    @app.post("/api/v1/upload/{action}/{field}")
    async def upload(action: str, field: str, request: Request):
        require(request)
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "raw binary upload required")
        name, entry = request.headers.get("x-filename"), request.headers.get("x-entry")
        if not name or len(name) > 1200 or (entry and len(entry) > 1200):
            raise HTTPException(400, "explicit filename required")
        if action not in ONLINE_ACTIONS:
            raise HTTPException(400, "operation not enabled")
        limit = file_limit(action, field)
        async with upload_slots:
            temp_path = None
            try:
                with NamedTemporaryFile(dir=service.root, delete=False) as temp:
                    temp_path = Path(temp.name)
                    received = 0
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > limit:
                            raise HTTPException(413, "upload exceeds size limit")
                        temp.write(chunk)
                return await asyncio.to_thread(call, service.upload, action, field, temp_path, name, entry)
            finally:
                if temp_path:
                    temp_path.unlink(missing_ok=True)

    @app.post("/api/v1/jobs")
    async def submit(request: Request):
        require(request)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_REQUEST:
                raise HTTPException(413, "request exceeds size limit")
            raw.extend(chunk)

        def unique(pairs):
            result = {}
            for k, v in pairs:
                if k in result:
                    raise ValueError("duplicate key")
                result[k] = v
            return result

        try:
            obj = json.loads(raw, object_pairs_hook=unique)
            if type(obj) is not dict or set(obj) != {"request_id", "action", "values"}:
                raise ValueError("invalid action request")
        except (ValueError, TypeError):
            raise HTTPException(400, "invalid action request") from None
        ident = await asyncio.to_thread(call, service.submit, obj["request_id"], obj["action"], obj["values"])
        return {"id": ident}

    @app.get("/api/v1/jobs")
    def jobs(request: Request):
        require(request)
        return call(service.jobs)

    @app.get("/api/v1/jobs/{ident}")
    def job(ident: str, request: Request):
        require(request)
        return call(service.job, ident)

    @app.post("/api/v1/jobs/{ident}/resume")
    async def resume(ident: str, request: Request):
        require(request)
        # The stored request is the only allowed input. Reject replacement bodies.
        async for part in request.stream():
            if part:
                raise HTTPException(400, "resume does not accept replacement input")
        return {"id": await asyncio.to_thread(call, service.resume, ident)}

    @app.get("/api/v1/jobs/{ident}/artifact")
    def artifact(ident: str, request: Request):
        require(request)
        path, info = call(service.artifact, ident)
        return FileResponse(
            path,
            filename=path.name,
            media_type="application/octet-stream",
            headers={"X-Artifact-SHA256": info["sha256"]},
        )

    @app.get("/api/v1/quote-watchlist")
    def quote_watchlist(request: Request, symbols: str):
        require(request)
        if len(symbols) > 1399:
            raise HTTPException(400, "Watchlist exceeds 200 symbols")
        return call(service.quote_watchlist, symbols.split(","))

    @app.get("/api/v1/quote/{symbol}")
    def quote(symbol: str, request: Request, refresh: bool = False):
        require(request)
        return call(service.quote, symbol, refresh=refresh)

    return app


def _worker_main():
    if len(sys.argv) != 3 or sys.argv[1] != "--worker":
        raise SystemExit(2)
    root = Path(sys.argv[2]).absolute()
    try:
        if root.resolve() != root or (root / "workspace.txt").read_text(encoding="utf-8") != MARKER:
            raise ValueError("invalid online workspace")
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ValueError("worker request exceeds limit")
        result = _execute_worker(root, json.loads(raw))
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": str(exc).replace(str(root), "[workspace]")[:500]}
    sys.stdout.buffer.write(encoded(result))


if __name__ == "__main__":
    _worker_main()
