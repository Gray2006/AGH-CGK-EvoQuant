"""Compare repeated local SDK runs, excluding file parsing, rendering and transport."""

import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from evoquant.financial_cognition import read
from evoquant.research_dispatch import CYCLE, dispatch


def compare(workspace, data):
    def separate():
        return [
            dispatch("financial-shadow-" + name, data, workspace=workspace)
            for name in ("monitor", "arena", "review", "lab")
        ]

    def cycle():
        report = dispatch(CYCLE, data, workspace=workspace)
        return [report[key] for key in ("monitor", "arena", "history", "lab")]

    reference = separate()
    assert reference == cycle()
    samples = {"separate": [], "cycle": []}
    for i in range(60):
        for run in (cycle, separate) if i % 2 else (separate, cycle):
            start = perf_counter_ns()
            result = run()
            samples[run.__name__].append((perf_counter_ns() - start) / 1e6)
            assert result == reference
    return {key: {"p50_ms": median(values), "p95_ms": sorted(values)[56]} for key, values in samples.items()}


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        print(json.dumps(compare(Path(root), read(Path(__file__).with_name("financial_shadow_synthetic.json")))))
