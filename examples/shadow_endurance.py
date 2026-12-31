"""Accelerated daily feed replay in a disposable private workspace. No sleeping or network."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from evoquant import shadow_service as service
from evoquant.financial_cognition import read
from evoquant.report import encoded


def exercise(folder, days=365):
    data = read(Path(__file__).with_name("financial_shadow_synthetic.json"))
    path = folder / "feed.json"
    path.write_bytes(encoded(data))
    clock = 1800000000
    started = perf_counter()
    errors = 0
    req = data["cognition"]["request"]
    with patch.object(service.time, "time", side_effect=lambda: clock):
        service.enable(folder, path, interval=10, budget=1)
        service.tick(folder)
        for day in range(days):
            clock += 86400
            if day % 60 == 0:
                path.write_text("{")
                if service.tick(folder)["status"] != "retry":
                    raise RuntimeError("corrupted source was not rejected")
                errors += 1
                clock += 20
            req["as_of"] = req["matures_at"]
            req["matures_at"] = (datetime.fromisoformat(req["as_of"]) + timedelta(days=1)).isoformat()
            data["bars"].append({"at": req["as_of"], "available_at": req["as_of"], "close": 104 + day % 2 * 2})
            temp = folder / "feed.tmp"
            temp.write_bytes(encoded(data))
            temp.replace(path)
            state = service.tick(folder)
            if state["runs"] != day + 2 or state["failures"] or state["execution_enabled"]:
                raise RuntimeError("cycle failed")
            clock += 10
            if service.tick(folder)["status"] != "unchanged":
                raise RuntimeError("duplicate not skipped")
        final = service.latest(folder)
        if final["monitor"]["ledger"]["seq"] != days + 1 or final["arena"]["registration"]["seq"] != days + 1:
            raise RuntimeError("ledger count mismatch")
        measured = service.status(folder)
        if (
            measured["skipped"] != days
            or measured.get("recoveries", 0) != errors
            or measured.get("failed_checks", 0) != errors
        ):
            raise RuntimeError("scheduler counters disagree with injected feed events")
        service.disable(folder)
    return {
        "schema": "evoquant.accelerated-service-test/1",
        "synthetic": True,
        "simulated_days": days,
        "elapsed_seconds": round(perf_counter() - started, 3),
        "successful_cycles": state["runs"],
        "unchanged_skipped": measured["skipped"],
        "invalid_recovered": measured.get("recoveries", 0),
        "last_decision": final["decision"],
        "execution_enabled": final["execution_enabled"],
    }


if __name__ == "__main__":
    with TemporaryDirectory() as workspace:
        print(json.dumps(exercise(Path(workspace))))
