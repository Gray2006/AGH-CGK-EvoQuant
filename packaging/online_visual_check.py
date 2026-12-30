"""Actual loopback gateway + phone/desktop Chromium views and reconnect proof."""

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from evoquant.desktop_service import reopen
from evoquant.online import initialize

parser = argparse.ArgumentParser()
parser.add_argument("--workspace", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
root = args.workspace.resolve()
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=False)
initialize(root)
token = (root / "owner.token").read_text(encoding="ascii").strip()
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
base = f"http://127.0.0.1:{port}"
auth = {"Authorization": "Bearer " + token}
errors = []
requests = []
with (out / "server.log").open("wb") as log:
    server = subprocess.Popen(
        [sys.executable, "-m", "evoquant", "online-serve", "--workspace", str(root), "--port", str(port)],
        stdout=log,
        stderr=log,
    )
    try:
        with httpx.Client(base_url=base, headers=auth, trust_env=False, timeout=5) as api:
            for _ in range(100):
                try:
                    if api.get("/api/v1/catalog").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError("actual server failed to start")
            with sync_playwright() as pw:
                executable = os.environ.get("EVO_CHROMIUM")
                channel = os.environ.get("EVO_BROWSER_CHANNEL")
                browser = pw.chromium.launch(
                    headless=True,
                    **({"executable_path": executable} if executable else {"channel": channel} if channel else {}),
                )
                phone = browser.new_context(
                    viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, accept_downloads=True
                )

                def connect(context):
                    page = context.new_page()
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("request", lambda req: requests.append(req.url))
                    page.goto(base)
                    page.locator("#token").fill(token)
                    page.locator("#connect").click()
                    expect(page.locator("#connection")).to_have_text("已连接", timeout=10000)
                    expect(page.locator("#workspace")).to_be_visible()
                    return page

                page = connect(phone)
                page.locator("#action").select_option("backtest")
                page.locator("#submit-job").click()
                expect(page.locator("#message")).to_contain_text("已受理", timeout=15000)
                # Close the first page with no wait for the research result.
                page.close()
                page = connect(phone)
                page.locator('[data-tab="reports"]').click()
                expect(page.locator("#jobs .task")).to_have_count(1, timeout=15000)
                page.locator("#jobs .task").click()
                expect(page.locator("#report-title")).to_contain_text("完成", timeout=30000)
                expect(page.locator("#artifact-info")).to_contain_text("已复验")
                jobs = api.get("/api/v1/jobs").json()
                assert len(jobs) == 1
                ident = jobs[0]["id"]
                job = api.get("/api/v1/jobs/" + ident).json()
                receipt = job["result"]["receipt"]
                assert receipt["verified_replay"] and receipt["data_as_of_session"]
                expect(page.locator("#artifact-info")).to_contain_text(receipt["engine_report_id"])
                expect(page.locator("#artifact-info")).to_contain_text(receipt["data_as_of_session"])
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                expect(page.locator("#metrics table")).to_be_visible()
                page.screenshot(path=str(out / "online-phone-report-390.png"), full_page=False)
                with page.expect_download() as downloaded:
                    page.locator("#artifact").click()
                path = Path(downloaded.value.path())
                assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["artifact_sha256"]
                expect(page.locator("#artifact-info")).to_contain_text("本机下载 SHA256 已核对")
                page.locator('[data-tab="quote"]').click()
                expect(page.locator("#fetch-quote")).to_be_disabled()
                page.locator("#read-quote").click()
                expect(page.locator("#quote-result")).to_contain_text("未获取行情")
                page.screenshot(path=str(out / "online-phone-quote-390.png"), full_page=False)
                # Independent desktop client, same engine report and date, no new job.
                desktop = browser.new_context(viewport={"width": 1440, "height": 900})
                d = connect(desktop)
                d.locator('[data-tab="reports"]').click()
                expect(d.locator("#jobs .task")).to_have_count(1, timeout=10000)
                d.locator("#jobs .task").click()
                expect(d.locator("#report-title")).to_contain_text(ident)
                expect(d.locator("#artifact-info")).to_contain_text(receipt["engine_report_id"])
                expect(d.locator("#artifact-info")).to_contain_text(receipt["data_as_of_session"])
                d.screenshot(path=str(out / "online-desktop-report-1440.png"), full_page=False)
                assert d.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                assert len(api.get("/api/v1/jobs").json()) == 1
                assert reopen(root / "research" / receipt["engine_report_id"])["verified"]
                assert not errors, errors
                assert all(url.startswith(base + "/") for url in requests), requests
                # No owner token stored in browser persistent storage.
                assert not re.search(re.escape(token), page.evaluate("JSON.stringify(localStorage)"))
                browser.close()
            (out / "receipt.json").write_text(
                json.dumps(
                    {
                        "job_count": 1,
                        "job_id": ident,
                        "engine_report_id": receipt["engine_report_id"],
                        "data_as_of_session": receipt["data_as_of_session"],
                        "artifact_sha256": receipt["artifact_sha256"],
                        "phone_viewport": 390,
                        "desktop_viewport": 1440,
                        "actual_server": True,
                        "closed_then_reconnected": True,
                        "desktop_replay_verified": True,
                        "network_outside_loopback": 0,
                        "synthetic_research_fixture": True,
                        "provider_enabled": False,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print("ACTUAL PHONE/DESKTOP SHARED BACKEND PASS")
    finally:
        server.terminate()
        server.wait(timeout=15)
