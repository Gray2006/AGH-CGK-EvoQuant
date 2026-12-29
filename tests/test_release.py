import re
import tomllib
from pathlib import Path

import pytest

from evoquant import __version__
from evoquant.cli import main


def test_release_version_matches_package_metadata_and_changelog():
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    assert metadata["project"]["version"] == __version__
    assert f"## {__version__} (" in (root / "CHANGELOG.md").read_text(encoding="utf-8")


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"evoquant {__version__}"
