"""Actual workbench handoff and CLI reproduction on the independent synthetic plan."""
from pathlib import Path

from evoquant.studio2 import Studio2


def test_sleeve_actions_registered_and_inputs_are_scoped(tmp_path):
    from evoquant.studio2_tools import ACTIONS

    for key in ("strategy-sleeve-allocation","strategy-sleeve-evaluate"):
        assert ACTIONS[key].tool=="portfolio"
    b=Studio2(tmp_path/"work")
    assert not b.run_action("strategy-sleeve-allocation",{"allocation_plan":str(Path("unselected.json"))})["ok"]
