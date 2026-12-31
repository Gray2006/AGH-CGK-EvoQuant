"""Explicit, fixed-source historical observations. No point-in-time guarantee."""

import csv
import io
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from itertools import pairwise
from urllib.request import Request, build_opener

from .financial_cognition import _number
from .forward_learning import replay, summary, update
from .live_data import _NoRedirect
from .prospective import observe
from .regime_research import compare
from .report import digest, encoded
from .research_dispatch import _storage

SOURCES = {
    "AAPL": "https://raw.githubusercontent.com/plotly/datasets/master/finance-charts-apple.csv",
    "USDJPY": "https://raw.githubusercontent.com/datasets/exchange-rates/master/data/daily.csv",
}
STOCKS = ("MSFT", "IBM", "SBUX")
FX = {"USDJPY": "Japan", "USDAUD": "Australia", "USDCAD": "Canada", "USDGBP": "United Kingdom"}
SOURCES.update(dict.fromkeys(STOCKS, "https://raw.githubusercontent.com/plotly/datasets/master/stockdata.csv"))
SOURCES.update(dict.fromkeys(FX, SOURCES["USDJPY"]))
LIMIT = 16 << 20


def parse(raw, symbol):
    if symbol not in SOURCES or len(raw) > LIMIT:
        raise ValueError("unsupported source or oversize response")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    column = "Exchange rate" if symbol in FX else "AAPL.Close" if symbol == "AAPL" else symbol
    required = {"Date", column}
    if symbol in FX:
        required.add("Country")
    fields = reader.fieldnames or []
    if not required.issubset(fields) or len(fields) != len(set(fields)):
        raise ValueError("invalid historical data header")
    today = datetime.now(UTC).date()
    rows = []
    missing = 0
    for row in reader:
        if None in row or any(row.get(key) is None for key in required):
            raise ValueError("incomplete historical row")
        if symbol in FX and row["Country"] != FX[symbol]:
            continue
        day = date.fromisoformat(row["Date"])
        if symbol not in STOCKS and day < date(2015, 1, 1):
            continue
        if day > today:
            raise ValueError("future observation")
        value = row[column]
        if value == "":
            missing += 1
            continue
        if rows and day.isoformat() <= rows[-1][0]:
            raise ValueError("duplicate or unordered dates")
        rows.append((day.isoformat(), _number(value, "0.00000001", 10**12)))
    if not 96 <= len(rows) <= 20000:
        raise ValueError("insufficient or excessive history")
    return rows, missing


def refresh(workspace, symbol):
    if symbol not in SOURCES:
        raise ValueError("unknown historical source")
    url = SOURCES[symbol]
    with build_opener(_NoRedirect).open(Request(url), timeout=20) as response:
        raw = response.read(LIMIT + 1)
    rows, missing = parse(raw, symbol)
    return record(workspace, symbol, rows, missing, digest(raw))


def record(workspace, symbol, rows, missing, source_hash):
    if symbol not in SOURCES or not 96 <= len(rows) <= 20000:
        raise ValueError("invalid history scope or length")
    rows = [(date.fromisoformat(day).isoformat(), _number(price, "0.00000001", 10**12)) for day, price in rows]
    if any(a[0] >= b[0] for a, b in pairwise(rows)) or rows[-1][0] > datetime.now(UTC).date().isoformat():
        raise ValueError("invalid chronological history")
    path = _storage(workspace) / "public-history.sqlite"
    if path.is_symlink():
        raise ValueError("redirected history database")
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS quotes(symbol TEXT, day TEXT, price REAL, PRIMARY KEY(symbol,day))")
        old = db.execute("SELECT day,price FROM quotes WHERE symbol=? ORDER BY day", (symbol,)).fetchall()
        if rows[: len(old)] != old:
            raise ValueError("history changed or truncated; preserve original and review separately")
        state = update(db, symbol, old, rows)
        db.executemany("INSERT INTO quotes VALUES (?,?,?)", ((symbol, *row) for row in rows[len(old) :]))
        result = {
            "schema": "evoquant.public-history/1",
            "symbol": symbol,
            "url": SOURCES[symbol],
            "prospective": observe(db, state, rows, source_hash),
            "received_at": datetime.now(UTC).isoformat(),
            "source_sha256": source_hash,
            "first": rows[0][0],
            "last": rows[-1][0],
            "appended": len(rows) - len(old),
            "missing": missing,
            "point_in_time_verified": False,
            "execution_enabled": False,
            "diagnostics": state["frozen"],
            "forward": summary(state, rows),
            "ensemble": compare([v for _, v in rows], state["origin"]),
        }
        result["receipt_id"] = digest(encoded(result))
        return result


def verify(workspace, symbol):
    path = _storage(workspace) / "public-history.sqlite"
    if symbol not in SOURCES or path.is_symlink() or not path.is_file():
        raise ValueError("no local series to verify")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT day,price FROM quotes WHERE symbol=? ORDER BY day", (symbol,)).fetchall()
        state = replay(db, symbol, rows)
        return {
            "schema": "evoquant.forward-replay/1",
            "symbol": symbol,
            "verified": True,
            "prospective": observe(db, state, rows),
            "forward": summary(state, rows),
            "ensemble": compare([v for _, v in rows], state["origin"]),
            "execution_enabled": False,
        }
