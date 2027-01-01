"""Reuse unchanged frozen synthetic fixtures; no actual market feed/user data."""

from __future__ import annotations

import importlib.util
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_legacy():
    path = Path(os.environ["EVO_PHASE8_BASELINE"]) / "src/evoquant/market_scan.py"
    spec = importlib.util.spec_from_file_location("evoquant._frozen_market_scan_phase3", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_fixture():
    spec = importlib.util.spec_from_file_location(
        "test_market_scan_frozen_phase3", Path(os.environ["EVO_PHASE8_BASELINE"]) / "tests/test_market_scan.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def entropy_fixture(fixture, *, n=22, count=1200):
    cfg, r, b = fixture.fixture(n=n, count=count)
    rs, bs = fixture.rows(r), fixture.rows(b)
    # Preserve price relationships while making values and timestamps largely
    # distinct across symbols/days. All still predeclared synthetic inputs.
    for j, row in enumerate(rs):
        day = row[0]
        t = datetime.fromisoformat(day + "T01:00:00+00:00") + timedelta(seconds=j % 10000)
        row[-1] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    for j, row in enumerate(bs):
        day = row[0]
        scale = 1 + ((j % count) + 1) * 0.000117
        for k in (2, 3, 4, 5, 8):
            if row[k]:
                row[k] = f"{float(row[k]) * scale:.6f}"
        row[6] = str(int(row[6]) + j)
        row[7] = f"{int(row[6]) * float(row[5]):.2f}"
        t = datetime.fromisoformat(day + "T07:00:00+00:00") + timedelta(seconds=j % 10000)
        row[-1] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    return cfg, fixture.raw(fixture.s.ROSTER, rs), fixture.raw(fixture.s.BARS, bs)
