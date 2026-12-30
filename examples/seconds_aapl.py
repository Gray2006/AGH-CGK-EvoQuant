"""Convert the pinned LOBSTER 2012-06-21 AAPL sample to first event per second."""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from evoquant.report import encoded
from evoquant.seconds import FIELDS, replay


def convert(messages, orderbook):
    if sha256(messages.read_bytes()).hexdigest() != "6562394b996138d5c4527b1282e77a1a385e844110550c34628fbd73bc5411e5":
        raise ValueError("unknown message file")
    if sha256(orderbook.read_bytes()).hexdigest() != "ed75450031996e81bdc5fc985f6afe6851c81d7b2b39bccf13c56d845fe6ff5d":
        raise ValueError("unknown book file")
    origin = int(datetime(2012, 6, 21, tzinfo=timezone(timedelta(hours=-4))).timestamp()) * 1000
    rows = [",".join(FIELDS)]
    last = -1
    with messages.open() as events, orderbook.open() as books:
        for event, book in zip(events, books, strict=True):
            ms = int(Decimal(event.split(",", 1)[0]) * 1000)
            if ms // 1000 == last:
                continue
            last = ms // 1000
            ask, asks, bid, bids = map(int, book.split(",", 4)[:4])
            rows.append(f"{origin + ms},AAPL.XNAS,{Decimal(bid) / 10000},{Decimal(ask) / 10000},{bids},{asks}")
    return ("\n".join(rows) + "\n").encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("messages", "book", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    raw = convert(args.messages, args.book)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "quotes.csv").write_bytes(raw)
    for fee in (1, 10):
        report = replay(raw, 1000, fee)
        (args.out / f"report-{fee}.json").write_bytes(encoded(report))
        print(
            fee,
            report["quotes"],
            report["marked_equity"],
            len(report["fills"]),
            report["risk_stop"],
            report["position"],
            report["gaps"],
        )
