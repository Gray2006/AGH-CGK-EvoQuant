"""Exercise the exact mobile HTML through a browser and record visual evidence."""
from __future__ import annotations

import argparse
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from evoquant.mobile import export_mobile

parser = argparse.ArgumentParser()
parser.add_argument("--workspace", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--report", type=Path)
parser.add_argument("--channel", default="msedge")
args = parser.parse_args()
args.workspace.mkdir(parents=True, exist_ok=True)
args.out.mkdir(parents=True, exist_ok=True)
shell = args.workspace / "shell"
export_mobile(shell)
if args.report is None:
    # Import the actual synthetic scanner fixture, not hardcoded UI result rows.
    import sys

    from evoquant.market_scan import scan
    from evoquant.report import encoded

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from test_market_scan import fixture

    args.report = args.workspace / "report.json"
    args.report.write_bytes(encoded(scan(*fixture(count=40, kind="synthetic"))))
report = json.loads(args.report.read_text(encoding="utf-8"))
coverage = report["coverage"][report["session"]]
server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(shell)))
Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}/"
errors, requests = [], []
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel or None, headless=True)
        for width, height in ((360, 800), (393, 873)):
            context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                          is_mobile=True, has_touch=True)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: requests.append(req.url))
            page.goto(url + "index.html")
            page.locator("#file").set_input_files(str(args.report))
            expect(page.locator("#ready")).to_have_text(str(coverage["feature_ready"]))
            assert page.locator("#coverage").inner_text() == f"{100 * coverage['coverage']:.2f}%"
            assert page.locator("#rankings .rank").count() == 5
            assert report["session"] in page.locator("#notice").inner_text()
            assert "非实时" in page.locator("#notice").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth===window.innerWidth")
            page.screenshot(path=str(args.out / f"mobile-market-{width}.png"))
            for target, ranking in report["rankings"].items():
                page.locator(f"[data-target={target}]").click()
                assert page.locator("#rankings .rank").first.locator("strong").inner_text() == ranking[0]["symbol"]
                assert (
                    page.locator("#rankings .rank").first.locator(".score small").inner_text() == "无校准值"
                ) == (ranking[0]["historical_calibrated_estimate"] is None)
                row = ranking[-1]
                page.locator("#search").fill(row["symbol"])
                assert page.locator("#rankings .number").inner_text() == str(len(ranking)).zfill(2)
                page.locator("#search").fill("")
            page.locator("[data-view=sectors]").click()
            assert page.locator("#sector-list .sector-row").count() == sum(
                x["mean_return"] is not None for x in report["sectors"].values()
            )
            page.screenshot(path=str(args.out / f"mobile-sectors-{width}.png"))
            page.locator("[data-view=risk]").click()
            for key, value in {"shares": "500", "cost": "10", "price": "8", "remain": "200", "stress": "20"}.items():
                page.locator("#" + key).fill(value)
            page.locator("#calculate").click()
            assert "800.00" in page.locator("#risk-result").inner_text()
            assert "320.00" in page.locator("#risk-result").inner_text()
            page.evaluate("window.scrollTo(0,0)")
            page.screenshot(path=str(args.out / f"mobile-risk-{width}.png"), full_page=True)
            page.locator("[data-view=market]").click()
            page.locator("#file").set_input_files(
                {"name": "invalid.json", "mimeType": "application/json", "buffer": b"{}"}
            )
            expect(page.locator("#notice")).to_contain_text("导入失败")
            assert page.locator("#ready").inner_text() == str(coverage["feature_ready"])
            # Real renderer must not display inflated coverage from a structurally valid but inconsistent report.
            tampered = json.loads(json.dumps(report))
            tampered["coverage"][report["session"]]["observed"] -= 1
            page.locator("#file").set_input_files(
                {"name": "inconsistent.json", "mimeType": "application/json", "buffer": json.dumps(tampered).encode()}
            )
            expect(page.locator("#notice")).to_contain_text("保留上一份报告")
            assert page.locator("#ready").inner_text() == str(coverage["feature_ready"])
            page.evaluate("navigator.serviceWorker.ready")
            # The ready worker may need one navigation to control this page.
            # Do not relax the app CSP or use eval-based polling.
            page.reload()
            assert page.evaluate("Boolean(navigator.serviceWorker.controller)")
            context.set_offline(True)
            page.reload()
            assert "尚未导入" in page.locator("#notice").inner_text()
            page.locator("#file").set_input_files(str(args.report))
            expect(page.locator("#ready")).to_have_text(str(coverage["feature_ready"]))
            context.close()
        browser.close()
    assert not errors, errors
    assert all(x.startswith(url) for x in requests), requests
    (args.out / "mobile-browser-receipt.json").write_text(json.dumps({
        "status": "PASS", "session": report["session"], "dataset_kind": report["dataset_kind"],
        "widths": [360, 393], "checks": ["native-report-import", "four-target-rankings", "symbol-search", "sectors",
                                        "risk", "bad-input", "coverage-consistency", "offline-reopen", "no-egress"]
    }, indent=2), encoding="utf-8")
finally:
    server.shutdown()
