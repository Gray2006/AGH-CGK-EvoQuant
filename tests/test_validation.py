import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest

from evoquant.data import FIELDS, parse, synthetic
from evoquant.research import research, subset
from evoquant.validation import mechanism_data, validate

pytest.importorskip("agh_cgk", reason="optional real CGK integration tests")


def prepared(tmp_path):
    study = synthetic()
    review, monitoring = mechanism_data()
    db = tmp_path / "study.sqlite"
    assert research(study, db)["holdout"]["selected_lookback"] == 5
    return study, review, monitoring, db


def rebuild(snapshot, mutate):
    rows = [",".join(FIELDS)]
    for i, b in enumerate(snapshot.bars):
        row = mutate(i, b)
        rows.append(",".join(str(v) for v in row))
    return parse(("\n".join(rows) + "\n").encode())


def test_real_cgk_review_rollback_restart_and_unseen_terminal_window(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    counts = []
    for budget in (2, 2, 4, 1, 1, 0, 24):
        r = validate(study, review, monitor, db, budget_windows=budget, source="synthetic_mechanism")
        counts.append((r["status"], r["new_window_pairs"], r["review_votes"], r["monitor_votes"]))
    assert counts == [
        ("partial_review", 2, 0, 0),
        ("partial_review", 2, 4, 0),
        ("partial_monitor", 4, 8, 0),
        ("partial_monitor", 1, 8, 1),
        ("rollback", 1, 8, 2),
        ("rollback", 0, 8, 2),
        ("rollback", 0, 8, 2),
    ]
    assert r["cgk_performance"]["state"] == "rollback"
    assert r["cgk_performance"]["recommended"] == "trend-v1-lookback20"
    assert r["automatic_deployment"] is False
    assert len(r["windows"]) == 10  # third monitor never evaluated
    assert r["model_calls"] == r["model_tokens"] == 0
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT COUNT(*) FROM trials").fetchone()[0] == 8
        assert con.execute("SELECT COUNT(*) FROM monitoring").fetchone()[0] == 2


def test_disjoint_dates_and_redated_duplicate_are_rejected(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    with pytest.raises(ValueError, match="chronological"):
        validate(study, review, review, db)
    copy = rebuild(
        subset(review, 0, 60), lambda i, b: (monitor.bars[i].day, b.open, b.close, b.volume, int(b.tradable))
    )
    with pytest.raises(ValueError, match="duplicate window"):
        validate(study, review, copy, db)


def test_frozen_plan_rejects_replacement(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    validate(study, review, monitor, db, budget_windows=0)
    changed = rebuild(monitor, lambda i, b: (b.day, b.open, b.close, b.volume + (1 if i == 0 else 0), int(b.tradable)))
    with pytest.raises(ValueError, match="plan already frozen"):
        validate(study, review, changed, db)


def test_rejected_first_round_never_evaluates_later_windows(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    flat = rebuild(
        review,
        lambda i, b: (b.day, Decimal(321) if i < 60 else b.open, Decimal(321) if i < 60 else b.close, b.volume, 1),
    )
    result = validate(study, flat, monitor, db)
    assert result["status"] == "review_rejected"
    assert result["review_votes"] == 4
    assert result["monitor_votes"] == 0
    assert len(result["windows"]) == 4
    assert validate(study, flat, monitor, db)["new_window_pairs"] == 0


def test_resume_after_cgk_receipt_committed_before_host_return(tmp_path, monkeypatch):
    from agh_cgk.tasks import TaskLedger

    study, review, monitor, db = prepared(tmp_path)
    original = TaskLedger.review

    def interrupted(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("simulated crash after real receipt")

    with monkeypatch.context() as m:
        m.setattr(TaskLedger, "review", interrupted)
        with pytest.raises(RuntimeError, match="after real receipt"):
            validate(study, review, monitor, db, budget_windows=4)
    result = validate(study, review, monitor, db, budget_windows=4)
    assert result["rounds"] == ["pending", "eligible"]
    assert result["review_votes"] == 8
    assert result["new_window_pairs"] == 4


def test_pause_on_three_joint_failures_and_no_fourth_vote(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    start = monitor.bars[0].day
    rows = [",".join(FIELDS)]
    for i in range(240):
        price = 100 + i // 60
        rows.append(f"{start + timedelta(days=i)},{price},{price},100000,1")
    flat = parse(("\n".join(rows) + "\n").encode())
    result = validate(study, review, flat, db)
    assert result["status"] == "pause"
    assert result["monitor_votes"] == 3
    assert result["cgk_performance"]["recommended"] is None
    assert len(result["windows"]) == 11


def test_hard_risk_stop_overrides_cgk_recommendation(tmp_path):
    study, review, monitor, db = prepared(tmp_path)

    def crash(i, b):
        if i < 60:
            # Candidate has opened after warmup, then the open crashes.
            p = 100 + i if i < 7 else 20
            return b.day, p, p, b.volume, 1
        return b.day, b.open, b.close, b.volume, 1

    crashed = rebuild(monitor, crash)
    result = validate(study, review, crashed, db)
    assert result["status"] == "host_risk_stop"
    assert result["monitor_votes"] == 1
    assert result["windows"][-1]["candidate_metrics"]["risk_stopped"]
    assert result["automatic_deployment"] is False
    assert validate(study, review, crashed, db)["new_window_pairs"] == 0


def test_missing_or_unfinished_study_fails_closed(tmp_path):
    study = synthetic()
    review, monitor = mechanism_data()
    db = tmp_path / "none.sqlite"
    with pytest.raises(ValueError, match="existing"):
        validate(study, review, monitor, db)
    assert not db.exists()
    research(study, db, budget=1)
    with pytest.raises(ValueError, match="finish"):
        validate(study, review, monitor, db)


def test_explicit_recompute_audit_detects_changed_numeric_metrics(tmp_path):
    import json

    study, review, monitor, db = prepared(tmp_path)
    r = validate(study, review, monitor, db)
    a = validate(study, review, monitor, db, budget_windows=0, audit_existing=True)
    assert a["status"] == r["status"] == "rollback"
    assert a["audited_existing_pairs"] == 10
    assert a["audit_backtests"] == 20
    assert a["audit_screening_backtests"] == 8
    assert a["audit_total_backtests"] == 28
    assert a["new_backtests"] == 0
    assert a["candidate_for_external_review"] is None
    with sqlite3.connect(db) as con:
        row = json.loads(con.execute("SELECT body FROM eq_review_windows WHERE idx=0").fetchone()[0])
        row["candidate_metrics"]["fees"] = "0.01"
        con.execute("UPDATE eq_review_windows SET body=? WHERE idx=0", (json.dumps(row),))
    with pytest.raises(ValueError, match="recomputed window metrics differ"):
        validate(study, review, monitor, db, budget_windows=0, audit_existing=True)


def test_resume_after_real_monitor_receipt_before_host_return(tmp_path, monkeypatch):
    from agh_cgk.tasks import TaskLedger

    study, review, monitor, db = prepared(tmp_path)
    validate(study, review, monitor, db, budget_windows=8)
    original = TaskLedger.monitor

    def interrupted(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("interrupted after monitor commit")

    with monkeypatch.context() as m:
        m.setattr(TaskLedger, "monitor", interrupted)
        with pytest.raises(RuntimeError, match="monitor commit"):
            validate(study, review, monitor, db, budget_windows=1)
    r = validate(study, review, monitor, db, budget_windows=1)
    assert r["monitor_votes"] == 2
    assert r["new_window_pairs"] == 1
    assert r["status"] == "rollback"


def test_validation_never_implicitly_finishes_interrupted_training_holdout(tmp_path):
    study, review, monitor, db = prepared(tmp_path)
    with sqlite3.connect(db) as con:
        con.execute("DELETE FROM eq_final")
    with pytest.raises(ValueError, match="holdout first"):
        validate(study, review, monitor, db, budget_windows=0)
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT COUNT(*) FROM eq_final").fetchone()[0] == 0


@pytest.mark.parametrize("target", ["training", "holdout", "cgk_receipt"])
def test_full_explicit_audit_rechecks_upstream_before_votes(tmp_path, target):
    import json

    study, review, monitor, db = prepared(tmp_path)
    with sqlite3.connect(db) as con:
        if target == "training":
            row = json.loads(con.execute("SELECT summary FROM eq_trials WHERE lookback=5").fetchone()[0])
            row["metrics"]["fees"] = "0.01"
            con.execute("UPDATE eq_trials SET summary=? WHERE lookback=5", (json.dumps(row),))
        elif target == "holdout":
            row = json.loads(con.execute("SELECT body FROM eq_final WHERE id=1").fetchone()[0])
            row["metrics"]["candidate"]["fees"] = "0.01"
            con.execute("UPDATE eq_final SET body=? WHERE id=1", (json.dumps(row),))
        else:
            con.execute("UPDATE attempts SET problem='inconsistent' WHERE sample=(SELECT sample FROM attempts LIMIT 1)")
    with pytest.raises(ValueError, match="screening"):
        validate(study, review, monitor, db, budget_windows=24, audit_existing=True)
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT COUNT(*) FROM trials").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM monitoring").fetchone()[0] == 0


def test_default_resume_rejects_candidate_mismatched_to_saved_training(tmp_path):
    import json

    study, review, monitor, db = prepared(tmp_path)
    with sqlite3.connect(db) as con:
        row = json.loads(con.execute("SELECT body FROM eq_final WHERE id=1").fetchone()[0])
        row["selected_lookback"] = 10
        con.execute("UPDATE eq_final SET body=? WHERE id=1", (json.dumps(row),))
    with pytest.raises(ValueError, match="frozen training ranking"):
        validate(study, review, monitor, db)
