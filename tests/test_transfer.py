import csv
import io
import json
from decimal import Decimal

import pytest

from evoquant.cli import main
from evoquant.market import FIELDS, mechanism_fixtures, parse_market
from evoquant.transfer import transfer_fixtures, transfer_study, verify_transfer

CUTOFF = "2020-06-15T00:00:00Z"


def datasets():
    return {name: parse_market(raw, p) for name, (p, raw) in transfer_fixtures().items()}


def modified(data, mode):
    rows = [",".join(FIELDS)]
    reader = csv.DictReader(io.StringIO(data.snapshot.raw.decode()))
    for i, r in enumerate(reader):
        if mode == "future" and r["open_at"] > CUTOFF:
            r["open"] = str(Decimal(r["open"]) * 2)
            r["close"] = str(Decimal(r["close"]) * 2)
        elif mode == "down" and r["close_at"] < CUTOFF:
            r["open"] = str(Decimal(200) - Decimal(i) / 2)
            r["close"] = str(Decimal(200) - Decimal(i + 1) / 2)
        elif mode == "future-down" and r["open_at"] > CUTOFF:
            r["open"] = str(Decimal(300) - Decimal(i) / 2)
            r["close"] = str(Decimal(300) - Decimal(i + 1) / 2)
        rows.append(",".join(r[k] for k in FIELDS))
    return parse_market(("\n".join(rows) + "\n").encode(), data.profile)


def chosen(report):
    return {f["held_out_market"]: f["peer_selected_lookback"] for f in report["folds"]}


def test_peer_only_leave_one_market_time_cutoff_and_cost_pressure():
    d = datasets()
    result = transfer_study(d, cutoff=CUTOFF)
    assert result["training_backtests"] == 16 and result["test_backtests"] == 32
    assert result["statistical_approval"] is False
    assert result["model_calls"] == 0 and result["automatic_deployment"] is False
    for fold in result["folds"]:
        assert fold["held_out_market"] not in fold["peer_training_markets"]
        assert len(fold["peer_training_markets"]) == 3
        assert fold["target_test_first"] > CUTOFF
        assert set(fold["regimes"]) == {"base", "double_cost"}
        for n in fold["peer_training_markets"]:
            assert result["profiles"][n]["training_last_close"] < CUTOFF
    assert sum(result["gate_counts"].values()) == 4
    assert verify_transfer(d, result)


def test_same_price_path_relabelled_as_four_markets_is_rejected():
    copies = {n: parse_market(raw, p) for n, (p, raw) in mechanism_fixtures(240).items()}
    with pytest.raises(ValueError, match="duplicate price path"):
        transfer_study(copies, cutoff=CUTOFF)


def test_future_target_changes_do_not_change_any_peer_choice_or_training_identity():
    d = datasets()
    original = transfer_study(d, cutoff=CUTOFF)
    changed = dict(d)
    changed["US_EQUITY"] = modified(d["US_EQUITY"], "future")
    revised = transfer_study(changed, cutoff=CUTOFF)
    assert chosen(original) == chosen(revised)
    assert (
        original["profiles"]["US_EQUITY"]["training_identity"] == revised["profiles"]["US_EQUITY"]["training_identity"]
    )
    assert original["profiles"]["US_EQUITY"]["identity"] != revised["profiles"]["US_EQUITY"]["identity"]


def test_heldout_training_excluded_and_peer_that_never_trades_forces_abstention():
    d = datasets()
    original = transfer_study(d, cutoff=CUTOFF)
    d["US_EQUITY"] = modified(d["US_EQUITY"], "down")
    revised = transfer_study(d, cutoff=CUTOFF)
    assert chosen(original)["US_EQUITY"] == chosen(revised)["US_EQUITY"]
    for f in revised["folds"]:
        if f["held_out_market"] != "US_EQUITY":
            assert f["transfer_abstained"] and f["transfer_gate"] == "abstained"


def test_recompute_rejects_tamper_and_invalid_time_cutoff():
    d = datasets()
    result = transfer_study(d, cutoff=CUTOFF)
    result["training"]["CN_A"]["5"]["net_return"] = "1000"
    assert not verify_transfer(d, result)
    with pytest.raises(ValueError):
        transfer_study(d, cutoff="2020-06-15T00:00:00+00:00")
    with pytest.raises(ValueError, match="insufficient"):
        transfer_study(d, cutoff="2020-01-03T00:00:00Z")


def test_cli_study_verify_and_path_escape(tmp_path, capsys):
    out = tmp_path / "transfer"
    assert main(["transfer-demo", "--out", str(out)]) == 0
    assert "SYNTHETIC_SIMULATION" in capsys.readouterr().out
    report = out / "report.json"
    manifest = out / "study.json"
    assert main(["verify-transfer", str(report), "--manifest", str(manifest)]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    spec = json.loads(manifest.read_text())
    spec["markets"]["CN_A"]["csv"] = "../private.csv"
    manifest.write_text(json.dumps(spec))
    assert main(["verify-transfer", str(report), "--manifest", str(manifest)]) == 2


def test_actual_cgk_training_only_and_idempotent_after_future_changes(tmp_path):
    pytest.importorskip("agh_cgk")
    import sqlite3

    from evoquant.transfer import learn_transfer_training

    d = datasets()
    report = transfer_study(d, cutoff=CUTOFF)
    db = tmp_path / "transfer.sqlite"
    first = learn_transfer_training(d, report, db)
    assert first["new_training_receipts"] == 16 and not first["heldout_results_ingested"]
    second = learn_transfer_training(d, report, db)
    assert second["new_training_receipts"] == 0
    d2 = dict(d)
    d2["US_EQUITY"] = modified(d["US_EQUITY"], "future")
    report2 = transfer_study(d2, cutoff=CUTOFF)
    third = learn_transfer_training(d2, report2, db)
    assert third["new_training_receipts"] == 0
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from attempts").fetchone()[0] == 16
        assert con.execute("select count(*) from trials").fetchone()[0] == 0
    report2["training"]["US_EQUITY"]["5"]["net_return"] = "9"
    with pytest.raises(ValueError, match="reproduce"):
        learn_transfer_training(d2, report2, tmp_path / "bad.sqlite")
    assert not (tmp_path / "bad.sqlite").exists()


def test_adverse_heldout_path_is_rejected_not_reselected():
    d = datasets()
    before = transfer_study(d, cutoff=CUTOFF)
    d["US_EQUITY"] = modified(d["US_EQUITY"], "future-down")
    after = transfer_study(d, cutoff=CUTOFF)
    assert chosen(before) == chosen(after)
    fold = next(f for f in after["folds"] if f["held_out_market"] == "US_EQUITY")
    assert fold["transfer_gate"] == "rejected_on_heldout"
    assert not fold["automatic_deployment"]
