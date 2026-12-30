"""Export the dependency-free mobile research viewer without serving or uploading data."""
from importlib.resources import files
from pathlib import Path

SHELL_FILES = (
    "index.html", "style.css", "app.js", "manifest.webmanifest", "sw.js", "icon-192.png", "icon-512.png"
)


def export_mobile(out: Path) -> None:
    """Create a fresh static app directory. Existing data is never overwritten."""
    data = files("evoquant").joinpath("mobile_app")
    payloads = {name: data.joinpath(name).read_bytes() for name in SHELL_FILES}
    out.mkdir(parents=False, exist_ok=False)
    for name, payload in payloads.items():
        with (out / name).open("xb") as target:
            target.write(payload)
