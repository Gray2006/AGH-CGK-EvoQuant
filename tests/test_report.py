import json

import pytest

from evoquant.cli import main
from evoquant.data import synthetic
from evoquant.engine import Config
from evoquant.report import digest, replay, write_run


def test_cli_demo_and_replay(tmp_path, capsys):
    out = tmp_path / "run"
    assert main(["demo", "--offline", "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SIMULATED"
    assert main(["replay", str(out / "manifest.json")]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "VERIFIED"
    assert "Simulation only" in (out / "report.html").read_text(encoding="utf-8")
    assert main(["demo", "--out", str(out)]) == 2  # no overwrite


def test_tampering_outputs_even_with_rewritten_hash_is_rejected(tmp_path):
    out = tmp_path / "run"
    manifest = write_run(out, synthetic(), Config(), 20, "synthetic")
    p = out / "results.json"
    changed = p.read_bytes() + b" "
    p.write_bytes(changed)
    with pytest.raises(ValueError, match="digest mismatch"):
        replay(out / "manifest.json")
    manifest["sha256"]["results.json"] = digest(changed)
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="recomputed output"):
        replay(out / "manifest.json")


def test_backtest_ingests_csv_and_never_mutates_input(tmp_path):
    data = tmp_path / "my.csv"
    data.write_bytes(synthetic().raw)
    before = data.read_bytes()
    out = tmp_path / "out"
    assert main(["backtest", "--csv", str(data), "--out", str(out)]) == 0
    assert data.read_bytes() == before
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"] == "user_csv"
    assert replay(out / "manifest.json")["status"] == "VERIFIED"


def test_replay_rejects_unexpected_artifact(tmp_path):
    out = tmp_path / "run"
    manifest = write_run(out, synthetic(), Config(), 20, "synthetic")
    manifest["sha256"]["../secrets"] = "0" * 64
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid artifact"):
        replay(out / "manifest.json")
