"""Reproduce the fixed 2015–2017 US stock research sample from a local Plotly CSV."""

import argparse
import csv
from dataclasses import asdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from evoquant.data import FIELDS
from evoquant.engine import Config
from evoquant.portfolio import ROTATION, SCHEMA, default_study, load_portfolio, portfolio_study
from evoquant.rank_research import factor_audit
from evoquant.report import digest, encoded
from evoquant.strategy_dsl import SCHEMA as DSL

SOURCE = "https://raw.githubusercontent.com/plotly/datasets/master/all_stocks_5yr.csv"
SHA = "6aea253cd19de60b568143991aaf1fa482456565c389205658d236e595e716cf"
SYMBOLS = ("MSFT", "JPM", "XOM", "WMT", "PFE", "KO", "IBM", "CAT")


def freeze(source, root):
    raw = source.read_bytes()
    if digest(raw) != SHA:
        raise ValueError("unexpected source revision")
    groups = {s: [",".join(FIELDS)] for s in SYMBOLS}
    rounded = 0
    for row in csv.DictReader(raw.decode("utf-8").splitlines()):
        symbol, day = row["Name"], row["date"]
        if symbol not in groups or not "2015-01-01" <= day < "2018-01-01":
            continue
        prices = [Decimal(row[k]) for k in ("open", "close")]
        if (
            not (0 < Decimal(row["low"]) <= min(prices) <= max(prices) <= Decimal(row["high"]))
            or int(row["volume"]) <= 0
        ):
            raise ValueError((symbol, day))
        op, cl = [p.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for p in prices]
        rounded += int([op, cl] != prices)
        groups[symbol].append(f"{day},{op},{cl},{row['volume']},1")
    root.mkdir(parents=True, exist_ok=False)
    assets = []
    for symbol, rows in groups.items():
        if len(rows) != 756:
            raise ValueError("unexpected session count")
        data = ("\n".join(rows) + "\n").encode()
        path = root / f"{symbol}.csv"
        path.write_bytes(data)
        assets.append(
            {
                "symbol": symbol,
                "csv": path.name,
                "sha256": digest(data),
                "weight": "0.1125",
                "strategies": [
                    {"weight": w, "spec": {"schema": DSL, "expression": e, "parameters": {}}}
                    for w, e in [("0.6", "close > sma(10)"), ("0.4", "momentum(5) > 0")]
                ],
            }
        )
    config = asdict(Config(initial_cash="100000"))
    manifest = {
        "schema": SCHEMA,
        "currency": "USD",
        "config": config,
        "max_asset_weight": "0.25",
        "rebalance_every": 5,
        "risk_lookback": 20,
        "allocation_mode": ROTATION,
        "assets": assets,
    }
    path = root / "manifest.json"
    path.write_bytes(encoded(manifest))
    (root / "source.json").write_bytes(encoded({"url": SOURCE, "sha256": SHA, "rounded_rows": rounded}))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    path = freeze(args.source, args.out)
    study = dict(
        default_study(), min_train=250, test_size=168, gap=1, modes=["equal_active", "inverse_volatility", ROTATION]
    )
    (args.out / "study.json").write_bytes(encoded(study))
    report = portfolio_study(path, study)
    (args.out / "report.json").write_bytes(encoded(report))
    _, assets, _, _ = load_portfolio(path)
    audit = [factor_audit(assets, f["train_end"], f["test_start"], f["test_end"]) for f in report["folds"]]
    (args.out / "factors.json").write_bytes(encoded(audit))


if __name__ == "__main__":
    main()
