"""Explicit offline research scan for both the packaged desktop and Python.

Never opens a GUI, provider, account or order route. Output and receipt are
exclusive new files; the original frozen application entry is unchanged.
"""

import argparse
from pathlib import Path

from . import market_scan
from .experimental_rank_native import InstalledRankBackend
from .report import digest, encoded


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(encoded(data))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("manifest", "roster", "bars", "out", "receipt"):
        parser.add_argument(f"--{key}", type=Path, required=True)
    parser.add_argument("--backend", choices=("legacy", "cache", "auto", "native", "adaptive-native"), default="legacy")
    args = parser.parse_args(argv)
    if args.out.resolve() == args.receipt.resolve() or args.out.exists() or args.receipt.exists():
        parser.error("output and receipt must be distinct new files")
    backend = None
    common = {
        "schema": "evoquant.offline-desktop-scan/1",
        "requested_backend": args.backend,
        "execution_enabled": False,
    }
    if args.backend in ("native", "adaptive-native"):
        try:
            backend = InstalledRankBackend(market_scan._percentiles)
        except ValueError:
            _write(args.receipt, {**common, "status": "native_unavailable_or_incompatible", "native_batches": 0})
            return 2
    audit = {}
    try:
        result = market_scan.scan_files(
            args.manifest,
            args.roster,
            args.bars,
            experimental_input_cache=args.backend == "cache",
            experimental_input_adaptive=args.backend in ("auto", "adaptive-native"),
            input_audit=audit,
            rank_batch=backend.rank if backend else None,
        )
    except (ValueError, OSError, TypeError, ArithmeticError):
        _write(args.receipt, {**common, "status": "input_rejected", "native_batches": 0})
        return 2
    payload = encoded(result)
    with args.out.open("xb") as stream:
        stream.write(payload)
    _write(
        args.receipt,
        {
            **common,
            "status": "complete",
            "report_sha256": digest(payload),
            "ranking": "native_explicit" if backend else "python",
            "native_batches": backend.native_batches if backend else 0,
            "native_columns": backend.native_columns if backend else 0,
            "python_batches": backend.python_batches if backend else None,
            "input_audit": audit,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
