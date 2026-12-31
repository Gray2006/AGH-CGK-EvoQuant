"""Replay the fixed public series in isolated workspaces."""

import json
from urllib.request import Request, build_opener

from forward_replay import simulate

from evoquant.live_data import _NoRedirect
from evoquant.public_history import LIMIT, SOURCES


def run():
    raw = {}
    results = {}
    for symbol, url in SOURCES.items():
        if url not in raw:
            with build_opener(_NoRedirect).open(Request(url), timeout=30) as response:
                raw[url] = response.read(LIMIT + 1)
        result = simulate(symbol, raw[url])
        results[symbol] = {key: result[key] for key in ("source_sha256", "method", "point_in_time_verified", "forward")}
    return results


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
