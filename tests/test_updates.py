from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import pytest

from evoquant import updates


def payload(tag="v0.10.0"):
    name = f"EvoQuant-{tag[1:]}-windows-x64.zip"
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "html_url": f"{updates.RELEASES_URL}/tag/{tag}",
        "assets": [
            {
                "name": name,
                "state": "uploaded",
                "size": 20,
                "browser_download_url": f"{updates.RELEASES_URL}/download/{tag}/{name}",
            }
        ],
    }


@pytest.mark.parametrize(("installed", "expected"), [("0.9.9", "available"), ("0.10.0", "current"), ("1.0.0", "ahead")])
def test_numeric_x_y_z_comparison(installed, expected):
    info = updates.assess_release(payload(), installed)
    assert info.state == expected and info.desktop_asset
    assert info.url == updates.RELEASES_URL + "/tag/v0.10.0"


@pytest.mark.parametrize(
    "changes",
    [
        {"draft": True},
        {"prerelease": True},
        {"tag_name": "v1.0.0-rc.1"},
        {"tag_name": "v1.0.0/../../"},
        {"html_url": "https://example.com/installer"},
        {"assets": "bad"},
    ],
)
def test_rejects_untrusted_release(changes):
    with pytest.raises((ValueError, TypeError)):
        updates.assess_release(payload() | changes, "0.1.0")


def test_only_official_desktop_asset():
    obj = payload()
    obj["assets"][0]["browser_download_url"] = "https://example.com/fake.zip"
    assert not updates.assess_release(obj, "0.1.0").desktop_asset
    obj["assets"] = []
    assert updates.assess_release(obj, "0.1.0").state == "available"


def test_update_settings_rate_limit_optout_and_invalid(tmp_path: Path):
    path = tmp_path / "settings.json"
    assert updates.load_settings(path).due(100000)
    settings = updates.UpdateSettings(True, 100000)
    updates.save_settings(path, settings)
    assert updates.load_settings(path) == settings
    assert not settings.due(100001) and settings.due(100000 + updates.CHECK_INTERVAL)
    assert settings.due(99999)
    updates.save_settings(path, updates.UpdateSettings(False, 100000))
    assert not updates.load_settings(path).due(200000)
    path.write_text("broken")
    assert not updates.load_settings(path).automatic


def test_transport_offline_nonfatal_and_fixed_request():
    with patch.object(updates, "build_opener") as opener:
        opener.return_value.open.side_effect = URLError("offline")
        assert updates.fetch_update("0.1.0").state == "unavailable"
        req = opener.return_value.open.call_args.args[0]
        assert req.full_url == updates.API_URL
        assert req.get_header("Authorization") is None
        assert opener.return_value.open.call_args.kwargs["timeout"] == 12.0


def test_transport_response_size_and_validity():
    import json
    from io import BytesIO

    class Response(BytesIO):
        status = 200

        def geturl(self):
            return updates.API_URL

    with patch.object(updates, "build_opener") as opener:
        opener.return_value.open.return_value = Response(json.dumps(payload()).encode())
        assert updates.fetch_update("0.1.0").state == "available"
        opener.return_value.open.return_value = Response(b"x" * (updates.MAX_RESPONSE + 1))
        assert updates.fetch_update("0.1.0").state == "unavailable"


def test_cached_newer_notice_survives_restart_and_version_upgrade(tmp_path):
    path = tmp_path / "settings.json"
    settings = updates.UpdateSettings(True, 100000, "v0.10.0", True)
    updates.save_settings(path, settings)
    recalled = updates.load_settings(path)
    assert recalled.prior_notice("0.9.9").state == "available"
    assert recalled.prior_notice("0.10.0").state == "current"
    assert recalled.prior_notice("1.0.0").state == "ahead"
    assert recalled.prior_notice("0.1.0").url == updates.RELEASES_URL + "/tag/v0.10.0"
    path.write_text('{"automatic":false,"last_attempt":1000}')
    assert updates.load_settings(path) == updates.UpdateSettings(False, 1000)
