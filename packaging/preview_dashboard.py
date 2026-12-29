"""Capture the actual native dashboard with an explicitly synthetic portfolio (CI only)."""

import argparse
import ctypes
import json
import sys
import time
import tkinter as tk
from pathlib import Path

from PIL import ImageGrab

from evoquant.desktop import Workbench

parser = argparse.ArgumentParser()
parser.add_argument("--workspace", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
args.out.mkdir(parents=True, exist_ok=True)
root = tk.Tk()
app = Workbench(root, args.workspace, offline=True)
root.geometry("1000x650+0+0")
root.update()
try:
    app.run_portfolio()
    deadline = time.monotonic() + 120
    while app.busy and time.monotonic() < deadline:
        root.update()
        time.sleep(0.025)
    assert app.portfolio_result["verified"]
    app.tabs.select(app.dashboard_tab)
    root.update()
    page = app.tabs.pages[str(app.dashboard_tab)][0]
    page.resize()
    root.update()
    assert app.dashboard.metric_values[0].get() != "—"

    def capture(name):
        root.update()
        if sys.platform == "win32":
            frame = ImageGrab.grab(window=ctypes.windll.user32.GetAncestor(root.winfo_id(), 2))
        else:
            x, y = root.winfo_rootx(), root.winfo_rooty()
            frame = ImageGrab.grab(bbox=(x, y, x + root.winfo_width(), y + root.winfo_height()))
        frame.save(args.out / name)

    capture("dashboard-native.png")
    # Also capture the lower reachable area at small window size.
    page.canvas.yview_moveto(1)
    capture("dashboard-lower.png")
    print(
        json.dumps(
            {
                "width": root.winfo_width(),
                "height": root.winfo_height(),
                "viewport": [page.canvas.winfo_width(), page.canvas.winfo_height()],
                "content": page._size,
                "xview": page.canvas.xview(),
                "yview": page.canvas.yview(),
            }
        )
    )
finally:
    root.destroy()
