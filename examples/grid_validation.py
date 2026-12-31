"""Fixed universe and horizons; do not optimize phase against test outcomes."""

import json
from fractions import Fraction
from tempfile import TemporaryDirectory
from urllib.request import Request, build_opener

from evoquant.live_data import _NoRedirect
from evoquant.public_history import LIMIT, SOURCES, parse, record, verify
from evoquant.report import digest


def run(workspace):
    downloads = {}
    results = {}
    for symbol, url in SOURCES.items():
        if url not in downloads:
            with build_opener(_NoRedirect).open(Request(url), timeout=30) as response:
                downloads[url] = response.read(LIMIT + 1)
        raw = downloads[url]
        rows, missing = parse(raw, symbol)
        report = record(workspace, symbol, rows, missing, digest(raw))
        rebuilt = verify(workspace, symbol)
        if rebuilt["ensemble"] != report["ensemble"] or rebuilt["forward"] != report["forward"]:
            raise ValueError("local replay mismatch")
        results[symbol] = {key: report[key] for key in ("url", "first", "last", "missing", "source_sha256", "ensemble")}
    raw_p = {
        f"{symbol}-{row['horizon']}": Fraction(row["conditional_p"])
        for symbol, result in results.items()
        for row in result["ensemble"]["horizons"]
    }
    adjusted = {k: min(Fraction(1), len(raw_p) * p) for k, p in raw_p.items()}
    return {
        "schema": "evoquant.grid-validation/1",
        "primary_brier_tests": {
            "method": "Bonferroni",
            "alpha": 0.05,
            "count": len(adjusted),
            "adjusted_p": {k: float(v) for k, v in adjusted.items()},
            "rejections": sum(v <= Fraction(1, 20) for v in adjusted.values()),
        },
        "previously_examined": ["AAPL", "USDJPY"],
        "independence_verified": False,
        "deployment_allowed": False,
        "results": results,
    }


if __name__ == "__main__":
    with TemporaryDirectory() as workspace:
        print(json.dumps(run(workspace), indent=2))
