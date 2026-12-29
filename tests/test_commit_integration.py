import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.independent_validation import write_demo
from evoquant.report import encoded


def test_generic_cli_first_result_and_replay(tmp_path, capsys):
    path = write_demo(tmp_path / "inputs")
    db = tmp_path / "commit.sqlite"
    assert main(["external-commit", "--manifest", str(path), "--commit-db", str(db)]) == 0
    c = json.loads(capsys.readouterr().out)
    assert c["outcomes_computed_by_commit"] is False
    key = c["commitment_sha256"]
    args = ["--manifest", str(path), "--commit-db", str(db), "--commitment", key]
    out = tmp_path / "receipt.json"
    assert main(["external-first-result", *args, "--out", str(out)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert "receipt_sha256" in receipt
    assert main(["external-first-result", *args, "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert main(["verify-external-commitment", *args]) == 0


def test_desktop_external_commitment_freeze(tmp_path):
    from evoquant.desktop_service import commit_external_experiment, reopen_committed_external

    original = write_demo(tmp_path / "inputs")
    c = commit_external_experiment(tmp_path / "workspace", original)
    assert c["receipt"] is None
    original.write_text("changed")
    first = reopen_committed_external(c["path"], evaluate=True)
    again = reopen_committed_external(c["path"], evaluate=True)
    assert first["receipt"] == again["receipt"] and first["verified"]
    assert first["receipt"]["validation"]["statistical_status"] == "descriptive_only"
    assert reopen_committed_external(c["path"]) == first


def test_sealed_training_cli_registration(tmp_path, capsys):
    pytest.importorskip("agh_cgk")
    from evoquant.data import FIELDS
    from evoquant.factor_exploration import exploration_catalog

    training = tmp_path / "training.csv"
    rows = [",".join(FIELDS)]
    for i in range(240):
        day = date(2019, 12, 31) - timedelta(days=239 - i)
        p = Decimal(100) + Decimal(i) / 100
        rows.append(f"{day},{p},{p + Decimal('.01')},100000,1")
    training.write_text("\n".join(rows) + "\n")
    catalog = tmp_path / "catalog.json"
    catalog.write_bytes(encoded(exploration_catalog()))
    args = [
        "--catalog",
        str(catalog),
        "--db",
        str(tmp_path / "training.sqlite"),
        "--csv",
        str(training),
        "--fee-fixed",
        "0",
        "--fee-bps",
        "0",
        "--slippage-bps",
        "0",
    ]
    assert main(["factor-explore", *args, "--budget", "16", "--seal"]) == 0
    trained = json.loads(capsys.readouterr().out)
    assert trained["sealed"]["review_hypothesis"] is not None
    manifest = write_demo(tmp_path / "external")
    m = json.loads(manifest.read_bytes())
    m["hypotheses"] = [trained["sealed"]["review_hypothesis"]]
    m["training_cutoff"] = trained["sealed"]["training_cutoff"]
    m["config"] = trained["manifest"]["config"]
    manifest.write_bytes(encoded(m))
    review_args = [*args, "--manifest", str(manifest), "--commit-db", str(tmp_path / "external.sqlite")]
    assert main(["factor-review-register", *review_args]) == 0
    c = json.loads(capsys.readouterr().out)
    assert c["sealed_training"] is not None
    review_args.extend(["--commitment", c["commitment_sha256"]])
    assert main(["factor-review-first", *review_args]) == 0
    assert "receipt_sha256" in json.loads(capsys.readouterr().out)
    assert main(["verify-factor-review-commitment", *review_args]) == 0
