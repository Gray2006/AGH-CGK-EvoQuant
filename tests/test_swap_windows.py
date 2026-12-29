import json
from copy import deepcopy

import pytest

from evoquant import derivatives as s
from evoquant import swap_windows as w
from evoquant.cli import main
from evoquant.desktop_service import reopen_swap_window, swap_window_experiment
from evoquant.report import digest, encoded


def fixture(tmp_path):
    p = tmp_path / "input"
    w.write_demo(p)
    raw, plan = (json.loads((p / k).read_bytes()) for k in ("manifest.json", "plan.json"))
    return raw, plan, p


def test_training_identical_to_single_and_windows_cash_reset(tmp_path):
    raw, plan, _ = fixture(tmp_path)
    r = w.study(raw, plan)
    single = s.research(raw)
    assert r["training"] == single["training"]
    assert r["selection"] == single["selection"]
    assert r["training_scope_sha256"] == single["training_scope_sha256"]
    assert len(r["windows"]) == 2 and [x["start"] for x in r["windows"]] == [60, 90]
    for win in r["windows"]:
        for run in win["runs"]:
            assert run["reconciled"] and run["shadow_replayed_bars"] == 30
            assert run["curve"][0]["equity"] == "10000" and not run["curve"][0]["positions"]
    changed = deepcopy(raw)
    changed["assets"][0]["bars"][70]["funding_rate"] = "0.01"
    new = {**plan, "manifest_sha256": digest(encoded(changed))}
    again = w.study(changed, new)
    assert again["selection"] == r["selection"] and again["training"] == r["training"]
    assert again["windows"][1] == r["windows"][1]
    with pytest.raises(ValueError):
        w.study(changed, plan)


@pytest.mark.parametrize("edges", [[80, 90], [59, 120], [100, 99, 120], [90, 121], [120], [90, 90, 120]])
def test_window_gaps_or_inadequate_warmup_refused(tmp_path, edges):
    raw, plan, _ = fixture(tmp_path)
    with pytest.raises(ValueError):
        w.study(raw, {**plan, "holdout_ends": edges})


def test_cli_and_desktop_replay(tmp_path):
    _, _, p = fixture(tmp_path)
    report = p / "report.json"
    args = ["--manifest", str(p / "manifest.json"), "--plan", str(p / "plan.json")]
    assert main(["swap-window-study", *args, "--out", str(report)]) == 0
    assert main(["verify-swap-window", *args, "--report", str(report)]) == 0
    report.write_bytes(b"{}")
    assert main(["verify-swap-window", *args, "--report", str(report)]) != 0
    x = swap_window_experiment(tmp_path, None, None)
    assert x["verified"] and reopen_swap_window(x["path"]) == x
