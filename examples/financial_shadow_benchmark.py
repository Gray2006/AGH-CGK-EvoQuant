"""Local synthetic CPU benchmark. No network, service, GUI or language model."""
import json
import platform
from pathlib import Path
from time import perf_counter_ns

from evoquant.financial_cognition import read
from evoquant.financial_shadow import TransitionModel, study


def measure(operation, count):
    samples = []
    begin = perf_counter_ns()
    for i in range(count):
        start = perf_counter_ns()
        operation(i)
        samples.append(perf_counter_ns() - start)
    elapsed = perf_counter_ns() - begin
    samples.sort()
    return {"calls": count, "calls_per_second": round(count * 1e9 / elapsed),
            **{f"p{p}_us": samples[count*p//100-1] / 1000 for p in (50, 95, 99)}}


if __name__ == "__main__":
    data = read(Path(__file__).with_name("financial_shadow_synthetic.json"))
    model = TransitionModel()

    def update(i):
        model.advance(20 if i % 2 else -10, training=True)
        return model.predict()

    for i in range(100):
        update(i)
    print(json.dumps({"python": platform.python_version(), "architecture": platform.machine(),
                      "update_and_predict": measure(update, 100000),
                      "replay_48_bars": measure(lambda _: study(data), 1000)}))
