"""Terminate a disposable worker before the checkpoint, then retry from disk."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evoquant import shadow_service as service


def interrupt(root):
    original = service._cycle

    def stop_before_checkpoint(*args, **kwargs):
        report = original(*args, **kwargs)
        if report["execution_enabled"] or report["monitor"]["ledger"]["seq"] != 1:
            raise RuntimeError("unexpected cycle")
        os._exit(73)

    with patch.object(service, "_cycle", stop_before_checkpoint):
        service.tick(root)


def exercise(root):
    service.enable(root, Path(__file__).with_name("financial_shadow_synthetic.json"), interval=10)
    process = subprocess.run([sys.executable, __file__, str(root)], check=False, timeout=60)
    if process.returncode != 73 or service.status(root)["runs"] != 0:
        raise RuntimeError("crash boundary not reached")
    for name in ("arena", "monitor"):
        path = root / "studio2-managed" / f"shadow-{name}.sqlite"
        with closing(sqlite3.connect(path)) as db:
            if (
                db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                or db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            ):
                raise RuntimeError("partial research checkpoint")
    result = service.tick(root)
    report = service.latest(root)
    if (
        result["runs"] != 1
        or report["arena"]["registration"]["seq"] != 1
        or report["monitor"]["ledger"]["seq"] != 1
        or result["receipt"] != report["receipt_id"]
    ):
        raise RuntimeError("inconsistent retry")
    return {
        "synthetic": True,
        "process_interrupted_before_checkpoint": True,
        "partial_records": 0,
        "completed_after_retry": result["runs"],
        "receipt": result["receipt"],
        "execution_enabled": report["execution_enabled"],
    }


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with TemporaryDirectory() as folder:
            print(json.dumps(exercise(Path(folder))))
    else:
        interrupt(Path(sys.argv[1]))
