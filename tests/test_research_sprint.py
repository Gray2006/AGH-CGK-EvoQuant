import json
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from evoquant import public_history, research_brief
from evoquant.cli import main
from evoquant.financial_cognition import read
from evoquant.research_dispatch import CYCLE, dispatch
from evoquant.research_models import diagnostics
from evoquant.studio2 import Studio2

FIXTURE = Path(__file__).parents[1] / "examples/financial_shadow_rollback.json"


def test_holdout_isolation_and_coverage(tmp_path):
    data = read(FIXTURE)
    paused = dispatch(CYCLE, data, workspace=tmp_path / "paused")
    assert paused["decision"] == "paused" and paused["diagnostics"] is None
    for i, bar in enumerate(data["bars"]):
        bar["close"] = 100 + 2 * (i % 2)
    report = dispatch(CYCLE, data, workspace=tmp_path)
    prices = [b["close"] for b in data["bars"][:128]]
    result = diagnostics(prices)
    assert report["diagnostics"] == result
    prices[-10:] = [77] * 10
    changed = diagnostics(prices)
    for a, b in zip(result["horizons"], changed["horizons"], strict=True):
        assert a["weights"] == b["weights"] and a["bins"] == b["bins"]
        assert a["holdout_count"] >= a["covered"]
    assert result["horizons"][1]["calibrated_brier"] is None
    with pytest.raises(ValueError):
        diagnostics(prices[:95])


def test_history_incremental_and_revisions(tmp_path):
    raw = "Date,AAPL.Close\n" + "".join(f"{date(2016, 1, 1) + timedelta(days=i)},{100 + i}\n" for i in range(100))
    rows, _ = public_history.parse(raw.encode(), "AAPL")

    def run(items):
        return public_history.record(tmp_path, "AAPL", items, 0, "a" * 64)["appended"]

    assert run(rows[:-1]) == 99 and run(rows) == 1 and run(rows) == 0
    with pytest.raises(ValueError):
        run(rows[:-1])
    with pytest.raises(ValueError):
        run([(rows[0][0], 3), *rows[1:]])
    assert run(rows) == 0
    for bad in ("Date,AAPL.Close,AAPL.Close\n", raw + "2016-01-01,7\n", raw + "2016-12-01,NaN\n"):
        with pytest.raises(ValueError):
            public_history.parse(bad.encode(), "AAPL")


def test_citations_and_conflicts():
    data = read(FIXTURE)
    answer = research_brief.answer(data, "所属行业")
    assert [r["id"] for r in answer["citations"]] == ["s1"]
    assert research_brief.answer(data, "事件")["status"] == "unknown"
    facts = data["cognition"]["evidence"]
    facts.append({**facts[1], "id": "other", "source": "another", "object": "other-sector"})
    result = research_brief.answer(data, "板块")
    assert result["status"] == "conflict" and not result["execution_enabled"]


def test_server_sync(tmp_path, monkeypatch):
    path = tmp_path / "summary.json"
    source = research_brief.snapshot(tmp_path)

    def transfer(args, **opts):
        assert "StrictHostKeyChecking=yes" in args and opts["check"]
        Path(args[-1]).write_text(json.dumps(source))

    monkeypatch.setattr(subprocess, "run", transfer)
    with pytest.raises(ValueError):
        research_brief.sync_summary("-oX", path)
    research_brief.sync_summary("evo-dev", path)
    assert read(path) == source
    source["state"]["runs"] = 1
    with pytest.raises(ValueError):
        research_brief.sync_summary("evo-dev", path)
    monkeypatch.setattr(research_brief.time, "time", lambda: source["exported"] + 601)
    assert research_brief.inspect_summary(read(path))["stale"]
    assert read(path)["state"]["runs"] == 0


def test_desktop_and_cli(tmp_path):
    ui = Studio2(tmp_path)
    path = tmp_path / "server.json"
    assert main(["shadow-service", "snapshot", "--workspace", str(tmp_path), "--out", str(path)]) == 0
    for action, source in (("shadow-summary", path), ("evidence-query", FIXTURE)):
        token = ui._tools._register_selection(action, "cognition_input", source)["token"]
        result = ui.run_action(action, {"cognition_input": token})
        assert result["ok"] and result["result"]["rows"], result
