"""Verify the actual APK contains the exact approved offline UI and icon."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

ASSETS = ("index.html", "style.css", "app.js", "manifest.webmanifest", "icon-192.png", "icon-512.png")


def verify(apk: Path, source: Path) -> dict:
    shell = source / "src/evoquant/mobile_app"
    with ZipFile(apk) as archive:
        names = archive.namelist()
        if len(set(names)) != len(names) or archive.testzip() is not None:
            raise ValueError("ambiguous or corrupt APK archive")
        if {n for n in names if n.startswith("assets/") and not n.endswith("/")} != {
            "assets/" + n for n in ASSETS
        }:
            raise ValueError("unexpected bundled assets")
        if not {"AndroidManifest.xml", "classes.dex", "resources.arsc"} <= set(names):
            raise ValueError("missing native APK payload")
        expected = {}
        for name in ASSETS:
            data = (shell / name).read_bytes()
            if archive.read("assets/" + name) != data:
                raise ValueError(f"bundled UI differs: {name}")
            expected[name] = hashlib.sha256(data).hexdigest()
        icons = [n for n in names if n.startswith("res/drawable-nodpi") and n.endswith("/evoquant_icon.png")]
        if len(icons) != 1 or archive.read(icons[0]) != (shell / "icon-192.png").read_bytes():
            raise ValueError("launcher icon differs from current approved icon")
    return {
        "schema": "evoquant.android-package/1",
        "status": "pass",
        "apk_sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "asset_sha256": expected,
        "launcher_icon_sha256": expected["icon-192.png"],
        "signature_verified_by_this_check": False,
        "device_launch_verified_by_this_check": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.apk, args.source)
    with args.receipt.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2, sort_keys=True)
        file.write("\n")


if __name__ == "__main__":
    main()
