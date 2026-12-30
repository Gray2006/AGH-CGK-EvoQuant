import json
from pathlib import Path

from evoquant.cli import main
from evoquant.mobile import SHELL_FILES, export_mobile


def test_mobile_export_has_only_shell_and_preserves_existing(tmp_path):
    out = tmp_path / "mobile"
    assert main(["mobile-export", "--out", str(out)]) == 0
    assert {p.name for p in out.iterdir()} == set(SHELL_FILES)
    original = (out / "index.html").read_bytes()
    assert main(["mobile-export", "--out", str(out)]) == 2
    assert (out / "index.html").read_bytes() == original
    assert "evoquant.market-scan-report/1" in (out / "app.js").read_text(encoding="utf-8")
    assert "localStorage" not in (out / "app.js").read_text(encoding="utf-8")


def test_mobile_manifest_and_icons(tmp_path):
    out = tmp_path / "app"
    export_mobile(out)
    manifest = json.loads((out / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        data = (out / icon["src"]).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        size = int(icon["sizes"].split("x")[0])
        assert int.from_bytes(data[16:20], "big") == size
        assert int.from_bytes(data[20:24], "big") == size
    assert not any(Path(name).suffix == ".json" for name in SHELL_FILES)


def test_android_preview_shell_has_no_network_or_native_js_bridge():
    from xml.etree import ElementTree

    root = Path(__file__).resolve().parents[1]
    android = root / "packaging" / "android"
    # The source tree and sdist include native preview build sources.
    manifest = ElementTree.parse(android / "AndroidManifest.xml").getroot()
    ns = "{http://schemas.android.com/apk/res/android}"
    assert not manifest.findall("uses-permission")
    assert manifest.find("application").get(ns + "allowBackup") == "false"
    assert manifest.find("application").get(ns + "usesCleartextTraffic") == "false"
    java = (android / "MainActivity.java").read_text(encoding="utf-8")
    assert "addJavascriptInterface" not in java
    assert "Intent.ACTION_OPEN_DOCUMENT" in java
    assert "setAllowFileAccess(false)" in java
    assert "setAllowUniversalAccessFromFileURLs(false)" in java
