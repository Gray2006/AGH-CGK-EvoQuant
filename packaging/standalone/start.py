import os
import sys
import traceback
from pathlib import Path

try:
    from evoquant.desktop import main

    path = Path(os.environ["LOCALAPPDATA"]) / "EvoQuant Preview" / "runs"
    sys.exit(main(["--offline", "--workspace", str(path), *sys.argv[1:]]))
except Exception:
    if sys.stderr is not None:
        raise
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, traceback.format_exc()[-1200:], "EvoQuant", 16)
    sys.exit(1)
