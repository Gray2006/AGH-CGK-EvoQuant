import json

import pytest
from test_market_scan import fixture

from evoquant import frozen_scan


def args(tmp_path, mode):
    config, roster, bars = fixture(count=280)
    for filename, payload in (
        ("manifest.json", json.dumps(config).encode()),
        ("roster.csv", roster),
        ("bars.csv", bars),
    ):
        (tmp_path / filename).write_bytes(payload)
    out = tmp_path / (mode + ".json")
    receipt = tmp_path / (mode + ".receipt")
    return (
        out,
        receipt,
        [
            "--manifest",
            str(tmp_path / "manifest.json"),
            "--roster",
            str(tmp_path / "roster.csv"),
            "--bars",
            str(tmp_path / "bars.csv"),
            "--out",
            str(out),
            "--receipt",
            str(receipt),
            "--backend",
            mode,
        ],
    )


def test_legacy_and_auto_exact(tmp_path):
    results = []
    for mode in ("legacy", "cache", "auto"):
        out, receipt, argv = args(tmp_path, mode)
        assert frozen_scan.main(argv) == 0
        results.append(out.read_bytes())
        report = json.loads(receipt.read_bytes())
        assert report["status"] == "complete" and report["ranking"] == "python"
        assert not report["execution_enabled"] and report["native_batches"] == 0
    assert len(set(results)) == 1


def test_native_absence_fails_closed(tmp_path, monkeypatch):
    def missing(*args, **kwargs):
        raise ImportError("test extension absence")

    monkeypatch.setattr("evoquant.experimental_rank_native.importlib.import_module", missing)
    out, receipt, argv = args(tmp_path, "native")
    assert frozen_scan.main(argv) == 2
    assert not out.exists()
    assert json.loads(receipt.read_bytes())["status"] == "native_unavailable_or_incompatible"
    with pytest.raises(SystemExit):
        frozen_scan.main(argv)
    assert not out.exists()


def test_native_actual_exact(tmp_path):
    pytest.importorskip("_evo_rank_native")
    legacy, _, argv = args(tmp_path, "legacy")
    assert frozen_scan.main(argv) == 0
    for mode in ("native", "adaptive-native"):
        out, receipt, argv = args(tmp_path, mode)
        assert frozen_scan.main(argv) == 0
        assert out.read_bytes() == legacy.read_bytes()
        report = json.loads(receipt.read_bytes())
        assert report["native_batches"] > 0 and report["native_columns"] > 0


def test_invalid_input_and_existing_receipt(tmp_path):
    out, receipt, argv = args(tmp_path, "legacy")
    (tmp_path / "roster.csv").write_text("invalid")
    assert frozen_scan.main(argv) == 2
    assert json.loads(receipt.read_bytes())["status"] == "input_rejected" and not out.exists()
    with pytest.raises(SystemExit):
        frozen_scan.main(argv)
