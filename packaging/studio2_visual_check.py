"""Render exact additive Studio2 HTML with output of the real verified engine."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from evoquant.studio2 import Studio2, _html

parser = argparse.ArgumentParser()
parser.add_argument("--workspace", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
args.out.mkdir(parents=True, exist_ok=True)
bridge = Studio2(args.workspace)
assert bridge.demo("CN_A")["ok"]
assert bridge.demo("US_EQUITY")["ok"]
result = bridge.demo("PORTFOLIO")
assert result["ok"], result
state = bridge.state()
report = state["snapshots"]["PORTFOLIO"]
assert len(report["rows"]) == 4 and report["market"] == "PORTFOLIO"
assert report["currency"] == "CNY" and "人工" in report["source"]
render_file = args.out / "verified-studio-render.html"
render_file.write_text(_html(state), encoding="utf-8")
errors = []
receipts = []
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    for width, height in ((1440, 983), (1024, 768)):
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(render_file.resolve().as_uri())
        page.locator(".cards section").first.wait_for()
        assert page.locator(".cards section").count() == 4
        assert page.locator("nav .main-nav").count() == 7
        assert page.locator("svg.plot").count() == 1
        assert page.get_by_text("DEMO-A", exact=False).count() >= 1
        assert page.locator(".value").first.inner_text().replace(",", "") == f"{float(report['equity']):.2f}"
        geometry = page.evaluate(
            "({viewport:innerWidth, document:document.documentElement.scrollWidth, height:document.documentElement.scrollHeight})"
        )
        assert geometry["document"] <= width + 1, geometry
        page.locator("#toast").wait_for(state="hidden", timeout=8000)
        page.screenshot(path=str(args.out / f"studio2-render-{width}x{height}.png"), full_page=False)
        receipts.append(
            {
                "width": width,
                "height": height,
                "geometry": geometry,
                "cards": 4,
                "nav": 7,
                "holdings": len(report["rows"]),
                "source": report["source"],
                "equity": report["equity"],
            }
        )
        page.locator("#nav-toggle").click()
        assert page.locator("nav [data-subtool]").count() == 15
        assert len(set(page.locator("nav [data-subtool]").evaluate_all("(els)=>els.map(x=>x.dataset.subtool)"))) == 15
        assert page.locator("nav [data-subtool=company]").count() == 1
        if width == 1440:
            page.locator("nav").evaluate("(el)=>el.scrollTop=0")
            # Full child controls, not blank trailing margins, must fit in the
            # expanded large-screen sidebar.
            visible = page.locator("nav").evaluate(
                "(el)=>{const a=el.getBoundingClientRect();return [...el.querySelectorAll('[data-subtool]')]"
                ".every(b=>{const r=b.getBoundingClientRect();return r.top>=a.top-1&&r.bottom<=a.bottom+1})}"
            )
            assert visible, "one or more full child controls are clipped on large desktop"
            page.screenshot(path=str(args.out / "studio2-expanded-sidebar.png"), full_page=False)
        page.close()
    browser.close()
assert not errors, errors
(args.out / "render-receipt.json").write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")
print("Visual verification PASS: real synthetic engine outputs, exact HTML, 1440 and 1024 CSS viewports")
