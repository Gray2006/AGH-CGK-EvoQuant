import csv
import io
import json

import pytest

from evoquant import plotly_sample as sample
from evoquant.cli import main
from evoquant.report import digest


def fixture():
    rows = ["Date,AAPL.Open,AAPL.High,AAPL.Low,AAPL.Close,AAPL.Volume,AAPL.Adjusted"]
    rows.extend(f"{d},110,112,107,111.000002,1000000,1" for d, *_ in sample.sessions())
    return "\n".join(rows).encode()


def test_download_offline_calendar(tmp_path, monkeypatch, capsys):
    raw = fixture()
    monkeypatch.setattr(sample, "SHA", digest(raw))
    monkeypatch.setattr(sample, "urlopen", lambda url, timeout: io.BytesIO(raw))
    args = ["history-sample", "--cache", str(tmp_path)]
    assert main([*args, "--offline"]) == 2
    assert main(args) == 0
    folder = json.loads(capsys.readouterr().out)["folder"]
    monkeypatch.setattr(sample, "urlopen", lambda *a, **k: pytest.fail("unexpected network"))
    assert main([*args, "--offline"]) == 0
    assert json.loads(capsys.readouterr().out)["folder"] == folder
    rows = list(csv.reader((tmp_path / folder / "market.csv").read_text().splitlines()))
    assert len(rows) == 44
    assert rows[5][4] == "2015-03-06T14:30:00Z"
    assert rows[6][4] == "2015-03-09T13:30:00Z"
    assert rows[1][7] == "111.00"
    assert "2015-04-03" not in {r[3] for r in rows}
    calendar = tmp_path / "calendar.csv"
    command = ["verify-history", folder, "--calendar", str(calendar)]
    calendar.write_text("".join(",".join(r[:6]) + "\n" for r in rows))
    assert main(command) == 0
    calendar.write_text(calendar.read_text().replace("13:30", "14:30"))
    assert main(command) == 2
    (tmp_path / (digest(raw) + ".csv")).write_bytes(b"bad")
    assert main(args) == 2


def test_reject_bad_download(tmp_path, monkeypatch):
    monkeypatch.setattr(sample, "urlopen", lambda url, timeout: io.BytesIO(b"bad"))
    with pytest.raises(ValueError, match="checksum"):
        sample.fetch_sample(tmp_path, False)
    assert not list(tmp_path.iterdir())


def test_bad_calendar_or_precision():
    with pytest.raises(ValueError, match="session"):
        sample.convert(fixture().replace(b"2015-03-02", b"2015-03-01"))
    with pytest.raises(ValueError):
        sample.convert(fixture().rsplit(b"\n", 1)[0])
    with pytest.raises(ValueError, match="sub-cent"):
        sample.cents("123.455")
