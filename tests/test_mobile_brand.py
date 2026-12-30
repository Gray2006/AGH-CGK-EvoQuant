import hashlib
from importlib.resources import files

import pytest

from evoquant.mobile import export_mobile

# Exact rendered derivatives of the approved rounded 768x768 project mark from 73f5dd9.
EXPECTED = {
    "icon-192.png": "26357e98dd971ec6cbca9c964bc1bc01186dd6a491d99abe80781289f98a27e3",
    "icon-512.png": "83c9ab5044ca3cab6236742ea90bb67b5dc221d1ca90fa3b36a6c6d2c50adf89",
}


def test_exported_mobile_icons_match_approved_artifacts(tmp_path):
    out = tmp_path / "app"
    export_mobile(out)
    for name, digest in EXPECTED.items():
        data = (out / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        assert data[25] == 6  # RGBA PNG, preserving transparent corners.
    sw = (out / "sw.js").read_text(encoding="utf-8")
    assert "evoquant-mobile-shell-3" in sw and 'cache:"reload"' in sw


def test_online_mobile_icons_match_offline_export(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from evoquant.online import create_app, initialize

    root = tmp_path / "gateway"
    initialize(root)
    with TestClient(create_app(root)) as c:
        for name, digest in EXPECTED.items():
            response = c.get("/static/" + name)
            assert response.status_code == 200 and response.headers["content-type"] == "image/png"
            assert response.headers["cache-control"] == "no-store"
            assert hashlib.sha256(response.content).hexdigest() == digest
            assert response.content == files("evoquant").joinpath("mobile_app", name).read_bytes()
