"""Small local desktop task history; never an automatic job retry queue."""

from __future__ import annotations

import re
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

RUN = re.compile(r"[a-z][a-z-]{0,40}-[a-f0-9]{32,64}\Z")
OPERATION = re.compile(r"[a-z][a-z-]{0,64}\Z")


def utc_now():
    return datetime.now(UTC).isoformat(timespec="seconds")


class DesktopTaskLog:
    """Commit a start before an operation; only its own session can finish it."""

    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()
        self.session = uuid4().hex
        self._active = set()
        self._lock = threading.Lock()

    def _path(self, *, create=False):
        folder = self.workspace / "studio2-managed"
        if create:
            folder.mkdir(exist_ok=True)
        if folder.is_symlink() or folder.resolve().parent != self.workspace:
            raise ValueError("工作区任务记录目录无效")
        path = folder / "desktop-task-history.sqlite"
        for candidate in (path, *(path.with_name(path.name + s) for s in ("-journal", "-wal", "-shm"))):
            if candidate.is_symlink() or (candidate.exists() and not candidate.is_file()):
                raise ValueError("工作区任务记录文件无效")
        return path

    def _connect(self, *, write=False):
        path = self._path(create=write)
        if not write and not path.exists():
            return None
        mode = "rwc" if write else "ro"
        db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and write:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                    raise ValueError("未知任务记录格式；保留原文件")
                db.execute("""CREATE TABLE tasks(
                    id INTEGER PRIMARY KEY,
                    session TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    title TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL CHECK(status IN ('running','complete','failed')),
                    run_id TEXT,
                    CHECK((status='running') = (finished_at IS NULL))
                )""")
                db.execute("PRAGMA user_version=1")
            elif version != 1:
                raise ValueError("未知任务记录版本；保留原文件")
            return db
        except BaseException:
            db.close()
            raise

    def begin(self, operation: str, title: str) -> int:
        if not OPERATION.fullmatch(operation) or not isinstance(title, str) or not 1 <= len(title) <= 120:
            raise ValueError("任务类型无效")
        with closing(self._connect(write=True)) as db, db:
            cursor = db.execute(
                "INSERT INTO tasks(session,operation,title,started_at,status) VALUES(?,?,?,?,'running')",
                (self.session, operation, title, utc_now()),
            )
            task_id = cursor.lastrowid
        with self._lock:
            self._active.add(task_id)
        return task_id

    def finish(self, task_id: int, *, success: bool, run_id: str | None = None):
        if run_id is not None and (not isinstance(run_id, str) or not RUN.fullmatch(run_id)):
            raise ValueError("任务报告标识无效")
        if not success:
            run_id = None
        try:
            with closing(self._connect(write=True)) as db, db:
                cursor = db.execute(
                    "UPDATE tasks SET status=?, finished_at=?, run_id=? WHERE id=? AND session=? AND status='running'",
                    ("complete" if success else "failed", utc_now(), run_id, task_id, self.session),
                )
                if cursor.rowcount != 1:
                    raise ValueError("任务不属于此运行会话或已结算")
        finally:
            with self._lock:
                self._active.discard(task_id)

    def recent(self, limit=6):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("任务记录查询数量无效")
        conn = self._connect()
        if conn is None:
            return []
        with closing(conn) as db:
            rows = db.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        with self._lock:
            active = set(self._active)
        output = []
        for row in rows:
            if row["status"] == "running":
                if row["session"] == self.session and row["id"] in active:
                    status, detail = "运行中", "本地操作 · 尚无结果"
                else:
                    status, detail = "待核对", "其他或此前运行会话未留下完成回执；不会自动重跑"
            elif row["status"] == "complete":
                status, detail = "完成", "本地操作已返回；报告与收益状态须另行复验"
            else:
                status, detail = "失败", "未接受此次新结果；已有文件保留"
            output.append({
                "id": row["id"], "operation": row["operation"], "title": row["title"],
                "status": status, "detail": detail, "started_at": row["started_at"],
                "finished_at": row["finished_at"], "run": row["run_id"],
            })
        return output
