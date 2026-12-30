"""Measure local deterministic kernel only; artificial inputs, no model/network."""
import copy
import json
import statistics
import time
from pathlib import Path

from evoquant.financial_cognition import evaluate, read

base = read(Path(__file__).with_name("financial_cognition_synthetic.json"))
inputs = []
for i in range(4000):
    data = copy.deepcopy(base)
    code = f"DEMO-{i:04d}"
    data["request"]["instrument"] = code
    for fact in data["evidence"]:
        if fact["subject"] == "DEMO-A":
            fact["subject"] = code
    inputs.append(data)
times = []
begin = time.perf_counter_ns()
for data in inputs:
    start = time.perf_counter_ns()
    report = evaluate(data)
    assert report["model_calls"] == 0 and not report["execution_enabled"]
    times.append((time.perf_counter_ns() - start) / 1e6)
total = (time.perf_counter_ns() - begin) / 1e6
print(json.dumps({"synthetic_contexts": len(inputs), "total_ms": total,
                  "p50_ms": statistics.median(times), "p95_ms": sorted(times)[3799],
                  "model_calls": 0, "network_calls": 0}))
