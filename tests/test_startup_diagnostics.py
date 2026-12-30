import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from evoquant import startup_diagnostics as sd
from evoquant import studio2


class FakeRegistry:
    HKEY_LOCAL_MACHINE = 1
    HKEY_CURRENT_USER = 2
    KEY_READ = 4
    KEY_WOW64_32KEY = 8
    KEY_WOW64_64KEY = 16
    REG_SZ = 1

    def __init__(self, values):
        self.values = values

    def OpenKey(self, hive, path, reserved, access):
        assert path == sd.RUNTIME_KEY and reserved == 0 and access & self.KEY_READ
        value = self.values.get((hive, access), FileNotFoundError())
        if isinstance(value, Exception):
            raise value
        return nullcontext(value)

    def QueryValueEx(self, key, name):
        assert name == "pv"
        return key


def test_runtime_probe_registered_missing_unknown_and_bad_values():
    good = FakeRegistry({(1, 12): ("130.0.1.2", 1), (2, 4): ("131.0.0.1", 1)})
    assert sd.runtime_probe(registry=good) == {"status": "registered", "version": "131.0.0.1"}
    assert sd.runtime_probe(registry=FakeRegistry({})) == {"status": "not_found", "version": None}
    assert sd.runtime_probe(registry=FakeRegistry({(1, 12): PermissionError()}))["status"] == "unknown"
    assert sd.runtime_probe(registry=FakeRegistry({(1, 12): ("0.0.0.0", 1)}))["status"] == "not_found"
    assert sd.runtime_probe(registry=FakeRegistry({(1, 12): ("not a version", 1)}))["status"] == "unknown"


def test_cli_startup_check_is_not_launch_proof_or_network(tmp_path):
    p = tmp_path / "probe.json"
    assert studio2.main(["--startup-check", "--receipt", str(p)]) == 0
    result = json.loads(p.read_bytes())
    assert result["schema"] == sd.SCHEMA and all(result["assets"].values())
    assert not result["gui_launch_verified"] and not result["automatic_installation"] and result["network_calls"] == 0
    original = p.read_bytes()
    with pytest.raises(SystemExit):
        studio2.main(["--startup-check", "--receipt", str(p)])
    assert p.read_bytes() == original
    with pytest.raises(SystemExit):
        studio2.main(["--startup-check", "--receipt", str(tmp_path / "other.json"), "--native-page", "dashboard"])
    assert not (tmp_path / "other.json").exists()


def test_failure_report_has_safe_reason_no_exception_text_or_overwrite(tmp_path, capsys):
    root = tmp_path / "diag"
    secret = "secret token and sensitive private account path"
    for _ in range(2):
        assert sd.report_failure("workspace", PermissionError(secret), diagnostic_root=root, show_dialog=False) == 2
    logs = list(root.glob("*.json"))
    assert len(logs) == 2
    for p in logs:
        raw = p.read_text()
        assert secret not in raw
        result = json.loads(raw)
        assert result["stage"] == "workspace" and result["error_type"] == "PermissionError"
        assert result["network_calls"] == 0 and not result["gui_launch_verified"]
    output = capsys.readouterr().err
    assert secret not in output and "Start-Legacy.cmd" in output


def test_default_window_start_failure_routes_stage_without_masking_self_test(tmp_path, monkeypatch):
    import sys

    calls = []
    monkeypatch.setattr(sd, "report_failure", lambda stage, exc: calls.append((stage, type(exc).__name__)) or 2)

    def fail_workspace(path):
        raise PermissionError("private path")

    original = studio2.Studio2
    monkeypatch.setattr(studio2, "Studio2", fail_workspace)
    assert studio2.main(["--workspace", str(tmp_path / "r")]) == 2
    assert calls == [("workspace", "PermissionError")]
    with pytest.raises(PermissionError):
        studio2.main(["--self-test", "--receipt", str(tmp_path / "r.txt"), "--workspace", str(tmp_path / "r")])
    assert len(calls) == 1
    monkeypatch.setattr(studio2, "Studio2", original)

    class Event:
        def __iadd__(self, fn):
            return self

    window = SimpleNamespace(events=SimpleNamespace(closing=Event()))

    def fail_start(**kwargs):
        raise RuntimeError("no browser runtime")

    monkeypatch.setitem(
        sys.modules, "webview", SimpleNamespace(create_window=lambda *a, **k: window, settings={}, start=fail_start)
    )
    assert studio2.main(["--workspace", str(tmp_path / "valid")]) == 2
    assert calls[-1] == ("webview-start", "RuntimeError")


def test_legacy_fallback_failure_is_visible(tmp_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("legacy component unavailable")

    seen = []
    monkeypatch.setattr(studio2, "_native_window", fail)
    monkeypatch.setattr(sd, "report_failure", lambda stage, exc: seen.append(stage) or 2)
    assert studio2.main(["--native-page", "dashboard", "--workspace", str(tmp_path)]) == 2
    assert seen == ["native-window"]
