import base64
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_active_studio2_brand_matches_same_runtime_header_bytes():
    p = ROOT / "src/evoquant"
    html = (p / "studio2.html").read_bytes()
    match = re.search(rb'<div class="brand"><img src="data:image/png;base64,([^" ]+)"', html)
    assert match
    header = (p / "assets/header-icon.png").read_bytes()
    assert base64.b64decode(match[1], validate=True) == header
    assert header[:8] == b"\x89PNG\r\n\x1a\n" and header[25] == 6
    assert struct.unpack_from(">II", header, 16) == (64, 64)
    assert (p / "assets/project-icon.png").read_bytes() == (ROOT / "assets/brand/project-icon.png").read_bytes()


def test_approved_executable_ico_has_all_expected_frames():
    ico = (ROOT / "assets/brand/project-icon.ico").read_bytes()
    assert struct.unpack_from("<HHH", ico) == (0, 1, 7)
    frames = set()
    for i in range(7):
        w, h, _, _, _, _, size, offset = struct.unpack_from("<BBBBHHII", ico, 6 + i * 16)
        assert offset >= 6 + 7 * 16 and size > 0 and offset + size <= len(ico)
        dims = w or 256, h or 256
        png = ico[offset : offset + size]
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack_from(">II", png, 16) == dims
        frames.add(dims)
    assert frames == {(n, n) for n in (16, 24, 32, 48, 64, 128, 256)}


def test_windows_start_help_contains_no_security_bypass():
    cmd = (ROOT / "packaging/Start-Legacy.cmd").read_text()
    assert "EvoQuant.exe" in cmd and "--native-page dashboard" in cmd and "_internal" in cmd
    assert "powershell" not in cmd.lower() and "reg " not in cmd.lower()
    helptext = (ROOT / "packaging/START-HERE.txt").read_text(encoding="utf-8")
    assert "WebView2" in helptext and "SHA-256" in helptext
