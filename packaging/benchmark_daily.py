"""Measure synthetic model and checked SQLite read paths independently."""

import json
import platform
import sqlite3
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from evoquant import fund_daily as daily
from evoquant.report import digest, encoded


def measure(action, repeats):
    action()
    timings = []
    for _ in range(repeats):
        start = perf_counter_ns()
        action()
        timings.append(perf_counter_ns() - start)
    timings.sort()
    return {
        "runs": repeats,
        "p50_us": median(timings) / 1000,
        "p95_us": timings[(95 * repeats - 1) // 100] / 1000,
        "p99_us": timings[(99 * repeats - 1) // 100] / 1000,
    }


def benchmark(root, size=252):
    from datetime import date, timedelta

    daily.run(root, "均衡", refresh=False)
    prices = [1000000 + (i * 197 + i * i) % 5000 for i in range(size)]
    records = []
    with sqlite3.connect(root / "daily-simulation.sqlite") as db:
        previous = ""
        for i, price in enumerate(prices):
            day = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
            row = {"day": day, "preference": "均衡", "equity": price, "previous": previous, "products": {}}
            if i >= 10:
                row["model_state"] = daily.next_checkpoint(records, price)
            raw = encoded(row)
            previous = digest(raw)
            db.execute("INSERT INTO nav VALUES(?,?,?,?)", ("均衡", day, raw, previous))
            records.append(row)
    db.close()
    legacy = [{"equity": p} for p in prices]
    assert daily.learn(records) == daily.learn(legacy)
    assert daily.next_checkpoint(records, prices[0]) == daily.next_checkpoint(legacy, prices[0])
    return {
        "synthetic": True,
        "observations": size,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "model_replay": measure(lambda: daily.next_checkpoint(legacy, prices[0]), 300),
        "model_increment": measure(lambda: daily.next_checkpoint(records, prices[0]), 300),
        "model_read": measure(lambda: daily.learn(records), 300),
        "minimal_ledger_read": measure(lambda: daily.run(root, "均衡", refresh=False), 100),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(benchmark(Path(directory)), indent=2))
