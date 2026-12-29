import sqlite3

import pytest

from evoquant.data import synthetic
from evoquant.engine import Config
from evoquant.research import research

pytest.importorskip("agh_cgk", reason="optional real CGK integration tests")


def test_actual_cgk_budget_restart_and_duplicate_prevention(tmp_path):
    snapshot = synthetic()
    db = tmp_path / "study.sqlite"
    first = research(snapshot, db, budget=2)
    assert first["status"] == "partial"
    assert first["new_training_backtests"] == 2
    assert first["new_holdout_backtests"] == 0
    assert first["holdout"] is None
    second = research(snapshot, db, budget=2)
    assert second["trial_count"] == 4
    assert second["new_training_backtests"] == 2
    assert second["new_holdout_backtests"] in {3, 4}
    assert second["holdout"]["status"] == "evaluated_not_approved"
    replay = research(snapshot, db, budget=4)
    assert replay["new_training_backtests"] == replay["new_holdout_backtests"] == 0
    assert replay["holdout"] == second["holdout"]
    assert replay["trials"] == second["trials"]
    assert replay["model_tokens"] == replay["model_calls"] == 0
    assert replay["identity"]["train_sha256"] != replay["identity"]["holdout_sha256"]
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from attempts").fetchone()[0] == 4
        assert con.execute("select count(*) from eq_final").fetchone()[0] == 1
        assert con.execute("select count(*) from facts").fetchone()[0] == 1


def test_cgk_database_is_bound_to_frozen_experiment(tmp_path):
    db = tmp_path / "study.sqlite"
    research(synthetic(), db, budget=1)
    with pytest.raises(ValueError, match="bound to another"):
        research(synthetic(), db, config=Config(fee_fixed="2"))
