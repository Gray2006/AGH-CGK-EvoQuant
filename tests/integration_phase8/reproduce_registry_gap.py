"""Frozen synthetic reproducer; no live trading/finance data."""

import copy
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sample():
    d = json.loads((Path(os.environ["EVO_PHASE8_BASELINE"]) / "examples/financial_shadow_synthetic.json").read_text())
    d["bars"][-1]["close"] = 99
    return d


def shift(data, days=400, mult=Decimal(10), source="shifted-relabel"):
    d = copy.deepcopy(data)
    delta = timedelta(days=days)
    times = {"as_of", "matures_at", "event_at", "published_at", "available_at", "assessed_at", "at"}

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in times and isinstance(v, str):
                    obj[k] = (datetime.fromisoformat(v) + delta).isoformat()
                else:
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(d)
    for b in d["bars"]:
        b["close"] = str(Decimal(str(b["close"])) * mult)
    d["source"] = source
    return d


if __name__ == "__main__":
    import os

    out = ROOT / "reproducer"
    out.mkdir(exist_ok=True)
    first, second = sample(), shift(sample())
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(os.environ["EVO_PHASE8_BASELINE"]) / "src"),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    paths = [out / "first.json", out / "second.json"]
    for p, d in zip(paths, (first, second), strict=True):
        p.write_text(json.dumps(d))
    db = out / "legacy.sqlite"

    def entry(action, path):
        args = [sys.executable, "-m", "evoquant", action, "--input", str(path), "--db", str(db)]
        proc = subprocess.run(args, env=env, cwd=out, check=True, capture_output=True, text=True, encoding="utf-8")
        return json.loads(proc.stdout)

    a = entry("financial-shadow-register", paths[0])
    b = entry("financial-shadow-register", paths[1])
    review = entry("financial-shadow-review", paths[1])
    from fractions import Fraction

    def ret(d):
        prices = [Fraction(Decimal(str(b["close"]))) for b in d["bars"]]
        return [v / u for u, v in pairwise(prices)]

    assert ret(first) == ret(second)
    assert not b["registration"]["flags"] and review["included"] == 2
    proof = {
        "first": {"decision": a["decision"], "flags": a["registration"]["flags"], "freeze": a["freeze_id"]},
        "second": {"decision": b["decision"], "flags": b["registration"]["flags"], "freeze": b["freeze_id"]},
        "exact_economic_return_sequence_equal": True,
        "series_count": len(first["bars"]),
        "legacy_review_included": review["included"],
        "legacy_selected": review["experts"]["direction"]["selected"],
        "execution_enabled": False,
        "independence_verified": False,
    }
    (ROOT / "reports/reproduced-gap.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof, indent=2))
