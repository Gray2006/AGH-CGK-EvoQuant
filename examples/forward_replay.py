"""Replay two public histories in isolated temporary workspaces, never the operator's ledger."""

import argparse
import json
from tempfile import TemporaryDirectory

from evoquant.public_history import SOURCES, record, verify
from evoquant.report import digest, encoded


def simulate(symbol, raw):
    from evoquant.public_history import parse

    rows, _ = parse(raw, symbol)
    split = len(rows) // 2
    if split < 96:
        raise ValueError("at least 192 rows required")
    with TemporaryDirectory() as root:
        for end in range(split, len(rows) + 37, 37):
            prefix = rows[:end]
            report = record(root, symbol, prefix, 0, digest(encoded(prefix)))
        replay = verify(root, symbol)
        if replay["forward"] != report["forward"]:
            raise ValueError("incremental and offline replay mismatch")
        replay.update(
            method="retrospective half-sample seed then batches of 37 observations",
            source_sha256=digest(raw),
            point_in_time_verified=False,
        )
        return replay


if __name__ == "__main__":
    from urllib.request import Request, build_opener

    from evoquant.live_data import _NoRedirect
    from evoquant.public_history import LIMIT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=tuple(SOURCES))
    args = parser.parse_args()
    with build_opener(_NoRedirect).open(Request(SOURCES[args.symbol]), timeout=20) as response:
        print(json.dumps(simulate(args.symbol, response.read(LIMIT + 1))))
