"""Independent deterministic synthetic panels: no market/feed/user data."""

from __future__ import annotations

import csv
import importlib.util
import io
import os
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from evoquant import market_scan as s

ROOT = Path(__file__).resolve().parent
SEED = 202701010411


def load_legacy():
    path = Path(os.environ["EVO_PHASE8_BASELINE"]) / "src/evoquant/market_scan.py"
    spec = importlib.util.spec_from_file_location("evoquant._frozen_market_scan_phase4", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def raw(fields, rows):
    f = io.StringIO(newline="")
    w = csv.writer(f, lineterminator="\n")
    w.writerow(fields)
    w.writerows(rows)
    return f.getvalue().encode()


def rows(blob):
    return list(csv.reader(io.StringIO(blob.decode())))[1:]


def sessions(n):
    d = date(2023, 8, 1)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def entropy_on(mode, d, n):
    third = d * 3 // n
    return mode == "entropy" or (mode == "mixed" and third == 1) or (mode == "reverse" and third != 1)


def generated(mode, *, n=22, count=1200, kind="sample"):
    if mode not in ("repeated", "entropy", "mixed", "reverse"):
        raise ValueError(mode)
    rng = random.Random(SEED + count * 101 + n * 1009)
    days = sessions(n)
    cfg = {
        "schema": s.SCHEMA,
        "as_of": days[-1] + "T10:00:00Z",
        "sessions": days,
        "scope": "mainboard",
        "dataset_kind": kind,
        "source": "phase4 independent synthetic panel",
        "roster_source": "phase4 synthetic roster",
    }
    roster = []
    bars = []
    # Variation across groups and days, not learned from prior experiment outcomes.
    group_price = [8.25 + k * 0.137 for k in range(24)]
    for ix, day in enumerate(days):
        rich = entropy_on(mode, ix, n)
        current = [p * (1 + (((ix * 5 + k * 3) % 9) - 4) * 0.0085) for k, p in enumerate(group_price)]
        known0 = datetime.fromisoformat(day + "T01:00:00")
        arrive0 = datetime.fromisoformat(day + "T07:00:00")
        for j in range(count):
            sym = f"{600101 + j:06d}"
            group = j % 24
            scale = 1 + ((j + 1) * 0.00000071 if rich else 0)
            op = round(group_price[group] * scale, 6)
            close = round(current[group] * scale, 6)
            limit = round(op * 1.10, 6)
            high = min(limit, round(max(op, close) * 1.002, 6))
            low = round(min(op, close) * 0.998, 6)
            if rich:
                # Unique-ish values, same defined decimal grammar and time bounds.
                volume = 100002 + j + ix * count + rng.randrange(1, 7)
                known = (known0 + timedelta(seconds=(j * 37 + ix * 13) % 10000)).strftime("%Y-%m-%dT%H:%M:%SZ")
                arrival = (arrive0 + timedelta(seconds=(j * 53 + ix * 17) % 10000)).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                volume = 100002 + (group % 8) * 1000 + (ix % 5) * 5000
                known = day + "T01:12:30Z"
                arrival = day + "T07:31:00Z"
            roster.append([day, sym, f"synthetic-sector-{j % 6}", "normal", known])
            bars.append(
                [
                    day,
                    sym,
                    f"{op:.6f}",
                    f"{high:.6f}",
                    f"{low:.6f}",
                    f"{close:.6f}",
                    str(volume),
                    f"{volume * close:.2f}",
                    f"{limit:.6f}",
                    arrival,
                ]
            )
        group_price = current
    return cfg, raw(s.ROSTER, roster), raw(s.BARS, bars)
