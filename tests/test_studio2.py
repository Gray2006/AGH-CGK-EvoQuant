"""Actual offline controller and original-source preservation tests."""

import json
from decimal import Decimal as D
from pathlib import Path

from evoquant import desktop_service as svc
from evoquant.studio2 import PAGES, Studio2, _html


def test_studio_four_assets_actual_replay(tmp_path):
    b = Studio2(tmp_path)
    assert b.state()["snapshots"] == {}
    assert b.demo("PORTFOLIO") == {"ok": True, "scope": "PORTFOLIO"}
    view = b.state()["snapshots"]["PORTFOLIO"]
    assert view["currency"] == "CNY" and "人工" in view["source"]
    assert len(view["rows"]) == 4 and len(view["sparks"]) == 4
    assert len(view["daily_changes"]) == 4
    assert all(row[0].startswith("DEMO-") for row in view["rows"])
    assert sum(D(row[3]) for row in view["rows"]) == D(view["holdings"])
    report = svc.reopen_portfolio(tmp_path / view["run"])
    assert (
        report["verified"]
        and report["report"]["results"]["base"]["curve"][-1]["equity_minor"] == D(view["equity"]) * 100
    )
    assert b.reports() == [view["run"]]
    assert b.replay(view["run"])["ok"]
    assert b.state()["snapshots"]["PORTFOLIO"]["equity"] == view["equity"]
    assert b.state()["tasks"][0]["status"] == "完成"


def test_scope_and_invalid_bridge_paths(tmp_path):
    b = Studio2(tmp_path)
    assert not b.demo("unknown")["ok"]
    for scope in ("GENERIC", "CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"):
        assert b.demo(scope)["ok"]
    state = b.state()
    assert set(state["snapshots"]) == {"GENERIC", "CN_A", "US_EQUITY", "HK_EQUITY", "CRYPTO_SPOT"}
    assert state["snapshots"]["GENERIC"]["currency"] == "未声明"
    for scope, currency in (("CN_A", "CNY"), ("US_EQUITY", "USD"), ("HK_EQUITY", "HKD"), ("CRYPTO_SPOT", "USDT")):
        assert state["snapshots"][scope]["currency"] == currency
    assert not b.replay("../report.json")["ok"]
    assert not b.native("../desktop")["ok"]
    assert len(PAGES) == 16


def test_replay_rejects_tampered_output(tmp_path):
    b = Studio2(tmp_path)
    assert b.demo("GENERIC")["ok"]
    snap = b.state()["snapshots"]["GENERIC"]
    path = tmp_path / snap["run"] / "results.json"
    obj = json.loads(path.read_text())
    obj["trend"]["metrics"]["end_equity"] = "9999999"
    path.write_text(json.dumps(obj))
    assert not b.replay(snap["run"])["ok"]
    assert b.state()["snapshots"]["GENERIC"] == snap
    assert b.state()["tasks"][0]["status"] == "失败"


def test_new_html_escapes_injected_state():
    out = _html({"version": "</script><img src=x>", "snapshots": {}, "tasks": []})
    assert "</script><img src=x>" not in out
    assert "\\u003c/script>" in out
    assert "connect-src 'none'" in out
    assert "unsafe-eval" not in out
    assert "unsafe-eval" in _html(webview_runtime=True)
    source = Path(__file__).parent.parent / "docs" / "studio.html"
    from hashlib import sha256

    # Git for Windows can materialize CRLF even when the canonical blob is unchanged.
    # The independent CI also checks the exact original blob SHA, not only this normalization.
    assert (
        sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        == "009ef85b69d25f1dfe853a46b0edc4adaca3d7547ba3ca8a1cbebaa21b36d8e7"
    )


def test_legacy_proportional_portfolio_view_still_replays(tmp_path):
    from evoquant.portfolio import portfolio_report, write_demo
    from evoquant.portfolio_integrity import LEGACY_CONTRACT
    from evoquant.report import digest, encoded

    run = tmp_path / ("portfolio-" + "0" * 32)
    path = write_demo(run)
    m = json.loads(path.read_bytes())
    # Same economic path, different raw bytes: old research allowed it.
    original = run / m["assets"][0]["csv"]
    replica = run / m["assets"][1]["csv"]
    raw = original.read_bytes().replace(b"\n", b"\r\n")
    replica.write_bytes(raw)
    m["assets"][1]["sha256"] = digest(raw)
    path.write_bytes(encoded(m))
    report = portfolio_report(path, contract=LEGACY_CONTRACT)
    assert "research_contract" not in report
    (run / "report.json").write_bytes(encoded(report))
    b = Studio2(tmp_path)
    assert b.replay(run.name)["ok"]
    assert b.state()["snapshots"]["PORTFOLIO"]["equity"] == str(
        D(report["results"]["base"]["curve"][-1]["equity_minor"]) / 100
    )
    # New research must reject this same proportional duplicate.
    import pytest

    with pytest.raises(ValueError, match="duplicate proportional economic"):
        portfolio_report(path)


def test_native_fallback_verification_keeps_legacy_entry_offline(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from evoquant import studio2

    checked = []
    monkeypatch.setitem(sys.modules, "evoquant.desktop", SimpleNamespace(main=lambda args: checked.append(args) or 0))
    args = [
        "--native-page",
        "dashboard",
        "--native-self-test",
        "--with-cgk",
        "--workspace",
        str(tmp_path),
        "--receipt",
        str(tmp_path / "receipt.txt"),
    ]
    assert studio2.main(args) == 0
    assert checked == [
        [
            "--self-test",
            "--offline",
            "--workspace",
            str(tmp_path),
            "--receipt",
            str(tmp_path / "receipt.txt"),
            "--with-cgk",
        ]
    ]
    import pytest

    with pytest.raises(SystemExit):
        studio2.main(["--native-self-test"])


def test_ui_busy_until_refresh_finishes():
    """Exercise the exact JS against delayed bridge promises, not a string assertion."""
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("optional Node runtime for asynchronous UI regression")
    root = Path(__file__).parent.parent
    result = subprocess.run(
        [node, str(root / "tests/studio2_lifecycle.cjs"), str(root / "src/evoquant/studio2.html")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "STUDIO2_BUSY_LIFECYCLE_PASS" in result.stdout


def test_preview_install_isolates_direct_launch(tmp_path, monkeypatch):
    import sys

    from evoquant.studio2 import _default_workspace

    original = _default_workspace()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Programs/EvoQuantPreview/EvoQuant.exe"))
    assert _default_workspace() == tmp_path / "EvoQuantPreview/runs"
    monkeypatch.setattr(sys, "executable", str(tmp_path / "portable/EvoQuant.exe"))
    assert _default_workspace() == original
