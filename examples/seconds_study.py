"""Run or resume an offline CGK quote study, writing a fresh JSON report."""

import argparse
from pathlib import Path

from evoquant.report import encoded
from evoquant.seconds_learning import learn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("quotes", type=Path)
    parser.add_argument("journal", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--train-rows", type=int, default=14000)
    parser.add_argument("--budget", type=int, default=4)
    parser.add_argument("--latency-ms", type=int, default=1000)
    parser.add_argument("--taker-bps", type=int, default=1)
    args = parser.parse_args()
    if args.output.exists() or args.output.resolve() == args.journal.resolve():
        parser.error("select an unused output path distinct from the journal")
    report = learn(
        args.quotes.read_bytes(),
        args.journal,
        train_rows=args.train_rows,
        budget=args.budget,
        latency_ms=args.latency_ms,
        taker_bps=args.taker_bps,
    )
    with args.output.open("xb") as stream:
        stream.write(encoded(report))
    print(report["decision"], len(report["trials"]), "/ 12")


if __name__ == "__main__":
    main()
