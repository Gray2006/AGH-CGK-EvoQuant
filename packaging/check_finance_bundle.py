"""Check the CGK dependency closure in the actual desktop executable."""

import sys

from PyInstaller.archive.readers import pkg_archive_contents

REQUIRED = {
    "agh_cgk",
    "agh_cgk.composition",
    "agh_cgk.experiments",
    "agh_cgk.exploration",
    "agh_cgk.semantics",
    "agh_cgk.tasks",
}


def main(executable: str) -> None:
    bundled = {
        name
        for name in pkg_archive_contents(executable)
        if name == "agh_cgk" or name.startswith("agh_cgk.")
    }
    if bundled != REQUIRED:
        raise SystemExit(
            f"Unexpected CGK modules: {sorted(bundled - REQUIRED)}\n"
            f"Missing CGK modules: {sorted(REQUIRED - bundled)}"
        )


if __name__ == "__main__":
    main(sys.argv[1])
