"""Materialize the exact official base for comparison without importing it as candidate."""

import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

BASE = "723f5cd962256581b7196e2917ff74e2b2589b04"
ROOT = Path(__file__).resolve().parents[2]

# Local Git history must contain the reviewed base; no network fallback.
_temp = tempfile.TemporaryDirectory(prefix="evoquant-frozen-base-")
archive = Path(_temp.name) / "baseline.tar"
with archive.open("wb") as stream:
    subprocess.run(
        ["git", "archive", BASE, "src", "examples", "tests/test_market_scan.py"], cwd=ROOT, stdout=stream, check=True
    )
with tarfile.open(archive) as tar:
    tar.extractall(_temp.name, filter="data")
os.environ["EVO_PHASE8_BASELINE"] = _temp.name
