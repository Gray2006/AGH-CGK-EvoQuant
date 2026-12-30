import pytest

from evoquant.seconds_learning import learn
from evoquant.studio2 import Studio2

pytest.importorskip("agh_cgk")


def sample(winning=False, change_test=False):
    lines = ["timestamp_ms,symbol,bid,ask,bid_size,ask_size"]
    for i in range(300):
        direction = winning if i < 150 or not change_test else not winning
        price = 101 if direction and i % 5 in (2, 3) else 100
        sizes = "100,10" if i % 5 == 0 else "10,100"
        lines.append(f"{1700000000000 + i * 1000},BTC-USDT,{price},{price}.01,{sizes}")
    return ("\n".join(lines) + "\n").encode()


def test_training_resumes_and_cash_is_explicit(tmp_path):
    db = tmp_path / "cgk.sqlite"
    first = learn(sample(), db, train_rows=150, budget=4)
    from agh_cgk import __version__

    assert first["cgk_version"] == __version__
    assert not first["complete"] and "control" not in first
    final = learn(sample(), db, train_rows=150, budget=12)
    assert final["new_trials"] == 8 and final["decision"] == "空仓"
    assert final["selected"] is None and not final["automatic_deployment"]
    assert final["test_first_ms"] - final["train_last_ms"] > 35000
    replay = learn(sample(), db, train_rows=150, budget=0)
    assert replay == {**final, "new_trials": 0}


def test_only_train_facts_reused(tmp_path):
    db = tmp_path / "cgk.sqlite"
    r = learn(sample(True), db, train_rows=150, budget=12)
    other = learn(sample(True, True), db, train_rows=150, budget=0)
    assert r["selected"] and r["selected"] == other["selected"]
    assert r["trials"] == other["trials"]
    assert r["holdout_gate"] == "通过" and other["holdout_gate"] != "通过"
    assert other["decision"] == "留出失败 · 不晋级"
    assert other["new_trials"] == 0
    assert learn(sample(True), db, train_rows=150, taker_bps=2, budget=1)["new_trials"] == 1


def test_invalid_split_and_bridge(tmp_path):
    p = tmp_path / "input.csv"
    p.write_bytes(sample())
    with pytest.raises(ValueError):
        learn(sample(), tmp_path / "early.sqlite", train_rows=180)
    app = Studio2(tmp_path / "work")
    token = app._tools._register_selection("learn-seconds", "quotes", p)["token"]
    result = app.run_action("learn-seconds", {"quotes": token, "train_rows": "150", "budget": "12"})
    assert result["ok"], result
    view = result["result"]
    assert len(view["rows"]) == 12 and view["data"]["decision"] == "空仓"
    assert (tmp_path / "work" / "studio2-managed" / view["data"]["path"]).is_file()


def test_unsupported_runtime_cannot_create_learning_ledger(tmp_path, monkeypatch):
    import agh_cgk

    monkeypatch.setattr(agh_cgk, "__version__", "1.4.1")
    ledger = tmp_path / "unsupported.sqlite"
    with pytest.raises(ValueError, match="tested CGK"):
        learn(sample(), ledger, train_rows=150)
    assert not ledger.exists()
