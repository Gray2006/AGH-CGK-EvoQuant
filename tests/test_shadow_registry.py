import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.shadow_registry import _conflicts, register
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_synthetic.json"


def sample():
    data = read(FIXTURE)
    data["bars"][-1]["close"] = 99
    return data


def test_repeated_selection_and_replay(tmp_path):
    path = tmp_path / "arena.sqlite"
    first = register(read(FIXTURE), path)
    assert first["decision"] == "retain_baseline"
    data = sample()
    data["source"] = "renamed"
    data["cognition"]["risk"]["estimated_cost_bps"] = 4
    second = register(data, path)
    entry = second["registration"]
    assert entry["original_decision"] == "review_only"
    assert second["decision"] == "retain_baseline" and second["reasons"] == ["holdout_reused"]
    assert entry["total_trials"] == 6 and entry["overlaps"] == 1
    assert register(read(FIXTURE), path) == first
    assert register(data, path) == second
    data["train_size"] += 1
    third = register(data, path)["registration"]
    assert "prior_holdout_in_training" in third["flags"] and third["total_trials"] == 9
    data["cognition"]["request"]["instrument"] = "DEMO-B"
    assert register(data, path)["registration"]["seq"] == 1


def test_intervals():
    assert not list(_conflicts([2, 4, 6], [0, 1, 2]))
    assert set(_conflicts([2, 4, 6], [1, 3, 5])) == {"holdout_reused", "prior_holdout_in_training"}
    assert set(_conflicts([1, 3, 5], [2, 4, 6])) == {"holdout_reused", "prior_training_in_holdout"}


def test_parallel_and_corruption(tmp_path):
    path = tmp_path / "arena.sqlite"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: register(sample(), path), range(8)))
    assert {r["registration"]["seq"] for r in results} == {1}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE arena_events SET payload='{}'")
    with pytest.raises(ValueError, match="checksum"):
        register(sample(), path)


def test_cli_and_studio_shared_registry(tmp_path, capsys):
    ui = Studio2(tmp_path / "work")
    action = "financial-shadow-arena"
    token = ui._tools._register_selection(action, "cognition_input", FIXTURE)["token"]
    result = ui.run_action(action, {"cognition_input": token})
    assert result["result"]["rows"][1]["登记时累计候选数"] == 3
    source = tmp_path / "changed.json"
    source.write_text(json.dumps(sample()))
    assert (
        main(
            [
                "financial-shadow-register",
                "--db",
                str(tmp_path / "work/studio2-managed/shadow-arena.sqlite"),
                "--input",
                str(source),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["registration"]["seq"] == 2
    assert not report["execution_enabled"] and not report["automatic_deployment"]
    assert not report["independence_verified"]


def test_read_only_review_and_exclusions(tmp_path):
    from evoquant.shadow_registry import review

    path = tmp_path / "arena #1.sqlite"
    data = read(FIXTURE)
    with pytest.raises(ValueError):
        review(data, path)
    assert not path.exists()
    first = register(data, path)
    register(sample(), path)
    before = path.read_bytes()
    result = review(data, path)
    assert result["included"] == result["overlap_excluded"] == 1
    assert result["matched"] == 2
    assert result["decision_reasons"] == {"weak_current_edge": 1}
    assert result["experts"]["direction"]["selected"] == 1
    assert result["experts"]["direction"]["failed"] == 0
    expert = result["experts"]["magnitude"]
    assert expert["latest_failure"]["receipt"] == first["registration"]["receipt"]
    assert expert["review_checks"] and expert["failed"] == 1
    assert not result["training_allowed"] and not result["execution_enabled"]
    assert path.read_bytes() == before
    req = data["cognition"]["request"]
    for field, value in (("as_of", "2025-01-02T08:00:00Z"), ("horizon_minutes", 60), ("instrument", "OTHER")):
        prior = req[field]
        req[field] = value
        assert review(data, path)["matched"] == 0
        req[field] = prior
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE arena_events SET payload='{}' WHERE seq=2")
    with pytest.raises(ValueError, match="checksum"):
        review(data, path)


def test_review_cli_and_studio(tmp_path, capsys):
    ui = Studio2(tmp_path / "work")
    for action in ("financial-shadow-arena", "financial-shadow-review"):
        token = ui._tools._register_selection(action, "cognition_input", FIXTURE)["token"]
        result = ui.run_action(action, {"cognition_input": token})
        assert result["ok"], result
    rows = result["result"]["rows"]
    assert rows[0]["纳入复盘"] == 1
    assert any(row.get("最近反例编号") == 1 for row in rows)
    path = tmp_path / "work/studio2-managed/shadow-arena.sqlite"
    assert main(["financial-shadow-review", "--input", str(FIXTURE), "--db", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["included"] == 1
