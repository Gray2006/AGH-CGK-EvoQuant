"""Local synthetic minute-cache read benchmark: no provider or exchange connection."""
import json
import statistics
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from evoquant import online
from evoquant.report import encoded


def main():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "service"
        online.initialize(path)
        now = 1800000000000
        service = online.Online(path, clock=lambda: now)
        try:
            symbols = [f"60{i:04d}" for i in range(200)]
            with service.db() as db:
                for s in symbols:
                    observation = {
                        "instrument": s, "provider": "sina_public_minute", "source_time_ms": now - 10000,
                        "captured_ms": now - 5000, "kind": "minute_snapshot", "currency": "CNY",
                        "market": "CN_A", "last": "10", "prices": dict.fromkeys(("open","high","low","close"),"10"),
                        "volume": "100", "amount": "1000",
                    }
                    db.execute("INSERT INTO quotes VALUES(?,?,?,?)", (s, encoded(observation).decode(), now - 5000, None))
            one, batch = [], []
            for _ in range(10):
                start = time.perf_counter()
                a = [service.quote(s) for s in symbols]
                one.append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                b = service.quote_watchlist(symbols)
                batch.append((time.perf_counter() - start) * 1000)
                assert a == b["results"] and b["network_calls"] == 0
            print(json.dumps({"n": len(symbols), "single_ms_p50": statistics.median(one),
                              "batch_ms_p50": statistics.median(batch),
                              "speedup": statistics.median(one) / statistics.median(batch),
                              "network_calls": 0, "kind": "synthetic"}))
        finally:
            service.close()


if __name__ == "__main__":
    main()
