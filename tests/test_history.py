import csv
import json
from dataclasses import asdict
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.history import HISTORY_FIELDS, CSVSource, import_history, verify_history
from evoquant.market import MARKETS, mechanism_fixtures
from evoquant.report import encoded

CUTOFF = "2024-01-01T00:00:00Z"


def sample(path, market="CN_A", **changes):
    profile, raw = mechanism_fixtures()[market]
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=HISTORY_FIELDS)
        writer.writeheader()
        for i, row in enumerate(csv.DictReader(raw.decode().splitlines())):
            prices = [Decimal(row[k]) for k in ("open", "close")]
            row.update(high=max(prices), low=min(prices), available_at=row["close_at"])
            if i == 0:
                row.update(changes)
            writer.writerow(row)
    return profile, raw


@pytest.mark.parametrize("market", sorted(MARKETS))
def test_round_trip(tmp_path, market, capsys):
    path = tmp_path / "input.csv"
    profile, raw = sample(path, market)
    config = tmp_path / "rules.json"
    config.write_bytes(encoded(asdict(profile)))
    args = [
        "history-import",
        "--csv",
        str(path),
        "--profile",
        str(config),
        "--as-of",
        CUTOFF,
        "--source",
        "fixture-v1",
        "--cache",
        str(tmp_path),
    ]
    assert main(args) == 0
    folder = tmp_path / json.loads(capsys.readouterr().out)["folder"]
    assert (folder / "market.csv").read_bytes() == raw
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["folder"] == str(folder)
    assert main(["verify-history", str(folder)]) == 0
    assert (
        main(
            [
                "market-backtest",
                "--csv",
                str(folder / "market.csv"),
                "--profile",
                str(folder / "profile.json"),
                "--out",
                str(tmp_path / "report.json"),
            ]
        )
        == 0
    )
    (folder / "market.csv").write_bytes(b"corrupt")
    assert main(args) == 2
    assert (folder / "market.csv").read_bytes() == b"corrupt"
    (folder / "market.csv").write_bytes(raw)
    (folder / "history.csv").write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    with pytest.raises(ValueError, match="manifest"):
        verify_history(folder)


@pytest.mark.parametrize(
    "changes",
    [
        {"available_at": "2010-01-01T00:00:00Z"},
        {"available_at": "2025-01-01T00:00:00Z"},
        {"available_at": "2023-01-01T00:00:00Z"},
        {"low": "0"},
        {"high": "0.01"},
        {"high": "NaN"},
        {"volume": "-1"},
        {"instrument": "OTHER"},
    ],
)
def test_bad_row_never_cached(tmp_path, changes):
    path = tmp_path / "input.csv"
    profile, _ = sample(path, **changes)
    with pytest.raises(ValueError):
        import_history(CSVSource("fixture", path), profile, CUTOFF, tmp_path / "cache")
    assert not (tmp_path / "cache").exists()
