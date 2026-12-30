"""Audit a pinned daily tick archive against the companion roster (optional DuckDB)."""

import argparse
from hashlib import sha256
from pathlib import Path

import duckdb

from evoquant.report import encoded


def coverage(ticks, roster):
    hashes = [sha256(p.read_bytes()).hexdigest() for p in (ticks, roster)]
    if hashes != [
        "2fc4a8db239033450220f5c00698722255dfb84642eb0e708720d570bbd24b74",
        "160a243d3a81bfdd89068d499864ffd79b32d518f480de6c594ca890b10eab30",
    ]:
        raise ValueError("unexpected snapshot")
    with duckdb.connect() as db:
        db.execute(
            """create table audit as
          select exchange,stock_code,stock_name,coalesce(n,0) as ticks,coalesce(valid,0) as observed
          from read_csv(?,all_varchar=true)
          full join (select exchange, stock_code,count(*) n,
            count(*) filter(where time between '09:25' and '15:00' and vol>0 and price>0) as valid
            from read_parquet(?) where date=20251231 group by 1,2)
          using(exchange,stock_code)""",
            [str(roster), str(ticks)],
        )
        rows = db.execute("""select exchange,count(stock_name),countif(ticks>0),countif(observed>0),sum(ticks)
            from audit group by exchange order by exchange""").fetchall()
        gaps = db.execute("""select exchange,stock_code,stock_name,ticks from audit
            where observed=0 or stock_name is null order by stock_code""").fetchall()
    return {
        "date": "2025-12-31",
        "sha256": hashes,
        "exchange_coverage_verified": False,
        "columns": ["exchange", "listed_in_file", "has_rows", "positive_price_volume_in_window", "raw_rows"],
        "counts": rows,
        "exceptions_exchange_code_name_rows": gaps,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("ticks", "roster", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    result = coverage(args.ticks, args.roster)
    with args.output.open("xb") as f:
        f.write(encoded(result))
