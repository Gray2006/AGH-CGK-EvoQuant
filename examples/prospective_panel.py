"""Fixed stock/FX panel. Keep the workspace across runs; archive each output separately."""

import argparse
import json
from pathlib import Path
from urllib.request import Request, build_opener

from evoquant.live_data import _NoRedirect
from evoquant.public_history import LIMIT, SOURCES, parse, record, verify
from evoquant.report import digest, encoded


def run(root, offline):
    results = {}
    downloads = {}
    for symbol, url in SOURCES.items():
        if not offline:
            if url not in downloads:
                with build_opener(_NoRedirect).open(Request(url), timeout=30) as response:
                    downloads[url] = response.read(LIMIT + 1)
            raw = downloads[url]
            rows, missing = parse(raw, symbol)
            issued = record(root, symbol, rows, missing, digest(raw))["prospective"]
        audited = verify(root, symbol)["prospective"]
        if not offline and issued != audited:
            raise ValueError("prospective replay mismatch")
        results[symbol] = audited
    scores = [score for report in results.values() for score in report["scores"]]
    report = {
        "schema": "evoquant.prospective-panel/1",
        "results": results,
        "issued": sum(s["issued"] for s in scores),
        "scored": sum(s["scored"] for s in scores),
        "excluded_backfill": sum(s["excluded_backfill"] for s in scores),
        "pending": sum(s["pending"] is not None for s in scores),
        "independence_verified": False,
        "execution_enabled": False,
    }
    report["receipt_id"] = digest(encoded(report))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.workspace, args.offline), indent=2))
