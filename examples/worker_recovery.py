"""Exercise actual worker process loss and restart against an isolated synthetic feed."""

import json
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from evoquant import shadow_service
from evoquant.research_brief import inspect_summary, publish_summary


def exercise(root):
    fixture = Path(__file__).with_name("financial_shadow_synthetic.json")
    shadow_service.enable(root, fixture, interval=10, budget=1)

    def wait_for(expected, crash):
        worker = subprocess.Popen([sys.executable, "-m", "evoquant", "shadow-service", "run", "--workspace", str(root)])
        try:
            deadline = time.monotonic() + 50
            while time.monotonic() < deadline:
                state = shadow_service.status(root)
                if worker.poll() is not None or state["status"] == "retry":
                    raise RuntimeError("worker failed")
                if state["status"] == expected:
                    return state
                time.sleep(0.25)
            raise TimeoutError(expected)
        finally:
            if crash:
                worker.kill()
            else:
                worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
                raise

    before = wait_for("completed", True)
    after = wait_for("unchanged", False)
    report = shadow_service.latest(root)
    snapshot = inspect_summary(publish_summary(root, root / "summary.json"))
    if (
        before["runs"] != 1
        or after["runs"] != 1
        or before["receipt"] != after["receipt"]
        or report["receipt_id"] != after["receipt"]
        or report["execution_enabled"]
        or snapshot["stale"]
        or snapshot["state"]["receipt"] != after["receipt"]
    ):
        raise RuntimeError("checkpoint or summary mismatch")
    return {
        "worker_restarted": True,
        "synthetic": True,
        "runs": after["runs"],
        "summary_matches": True,
        "execution_enabled": False,
        "systemd_verified": False,
    }


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        print(json.dumps(exercise(Path(root))))
