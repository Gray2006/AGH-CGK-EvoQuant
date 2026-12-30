import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_android", ROOT / "packaging/android/verify_preview.py")
verify_android = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_android)


def package(path, change=None, extra=None, omit=None):
    """Minimal test ZIP only; it is deliberately not an installable APK."""
    shell = ROOT / "src/evoquant/mobile_app"
    contents = {
        "AndroidManifest.xml": b"test",
        "classes.dex": b"test",
        "resources.arsc": b"test",
        "res/drawable-nodpi-v4/evoquant_icon.png": (shell / "icon-192.png").read_bytes(),
    }
    contents.update({"assets/" + n: (shell / n).read_bytes() for n in verify_android.ASSETS})
    if change:
        contents[change] = b"wrong bytes"
    if extra:
        contents[extra] = b"unexpected"
    if omit:
        del contents[omit]
    with ZipFile(path, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)
    return path


def test_exact_source_receipt_is_not_signature_or_device_proof(tmp_path):
    result = verify_android.verify(package(tmp_path / "test.apk"), ROOT)
    assert result["status"] == "pass"
    assert result["asset_sha256"]["icon-192.png"] == result["launcher_icon_sha256"]
    assert not result["signature_verified_by_this_check"]
    assert not result["device_launch_verified_by_this_check"]


@pytest.mark.parametrize("options", [
    {"change": "assets/app.js"},
    {"change": "res/drawable-nodpi-v4/evoquant_icon.png"},
    {"extra": "assets/private.json"},
    {"omit": "classes.dex"},
    {"omit": "assets/icon-512.png"},
])
def test_bad_candidate_rejected(tmp_path, options):
    with pytest.raises(ValueError):
        verify_android.verify(package(tmp_path / "bad.apk", **options), ROOT)
