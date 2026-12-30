"""Loopback Chromium proof for the new authenticated audit actions (synthetic only)."""

import argparse
import csv
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from evoquant import intraday_snapshot as snapshot
from evoquant import market_scan as ms
from evoquant.market_audit_ui import HISTORICAL, SNAPSHOT, STAGES
from evoquant.online import initialize

parser = argparse.ArgumentParser()
parser.add_argument("--workspace", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
root, out = args.workspace.resolve(), args.out.resolve()
out.mkdir(parents=True, exist_ok=False)
initialize(root)
token = (root / "owner.token").read_text(encoding="ascii").strip()


def csv_bytes(fields, records):
    f = io.StringIO(newline="")
    w = csv.writer(f, lineterminator="\n")
    w.writerow(fields)
    w.writerows(records)
    return f.getvalue().encode()


def snapshot_fixture():
    day = "2026-01-05"
    stamp = day + "T02:00:00Z"
    config = {
        "schema": snapshot.SCHEMA,
        "session": day,
        "as_of": stamp,
        "calendar": [day],
        "scope": "mainboard",
        "dataset_kind": "synthetic",
        "source": "local:visual-fixture",
        "roster_source": "synthetic dated fixture",
        "batches": [{"id": k, "status": "ok", "requested_at": stamp, "received_at": stamp} for k in snapshot.MARKETS],
    }
    roster, quotes = [], []
    for exch, base in (("SH", 600001), ("SZ", 1)):
        for i in range(500):
            symbol = f"{base + i:06d}"
            roster.append([day, symbol, "fixture-sector", "normal", day + "T00:00:00Z"])
            if exch == "SH":  # explicit incomplete cross-section
                quotes.append([day, symbol, exch, stamp, "10", "10", "11", "9", "10.5", "1000", "10000"])
    return json.dumps(config).encode(), csv_bytes(ms.ROSTER, roster), csv_bytes(snapshot.BAR, quotes)


def history_fixture():
    # The existing independent tests provide deterministic sample-only daily data.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from test_market_scan import fixture

    cfg, roster, bars = fixture(n=45, count=20, kind="sample")
    return json.dumps(cfg).encode(), roster, bars


with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
base = f"http://127.0.0.1:{port}"
errors, requests = [], []
with (out / "server.log").open("wb") as log:
    server = subprocess.Popen(
        [sys.executable, "-m", "evoquant", "online-serve", "--workspace", str(root), "--port", str(port)],
        stdout=log,
        stderr=log,
    )
    try:
        with httpx.Client(
            base_url=base, headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=5
        ) as api:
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
                executable, channel = os.environ.get("EVO_CHROMIUM"), os.environ.get("EVO_BROWSER_CHANNEL")
                browser = pw.chromium.launch(
                    headless=True,
                    **({"executable_path": executable} if executable else {"channel": channel} if channel else {}),
                )
                phone = browser.new_context(
                    viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, accept_downloads=True
                )
                desktop = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)

                def connect(context):
                    page = context.new_page()
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("request", lambda req: requests.append(req.url))
                    page.goto(base)
                    page.locator("#token").fill(token)
                    page.locator("#connect").click()
                    expect(page.locator("#connection")).to_have_text("已连接", timeout=10000)
                    return page

                def submit(page, action, blobs, stage=None):
                    page.locator('[data-tab="research"]').click()
                    page.locator("#action").select_option(action)
                    if stage:
                        page.locator("#f-stage").select_option(stage)
                    for field, name, mime, content in zip(
                        ("scan_manifest", "scan_roster", "scan_bars"),
                        ("manifest.json", "roster.csv", "bars.csv"),
                        ("application/json", "text/csv", "text/csv"),
                        blobs,
                        strict=True,
                    ):
                        page.locator("#f-" + field).set_input_files({"name": name, "mimeType": mime, "buffer": content})
                    page.locator("#submit-job").click()
                    expect(page.locator("#message")).to_contain_text("已受理", timeout=15000)
                    ident = page.locator("#message").inner_text().split()[-1]
                    for _ in range(100):
                        job = api.get("/api/v1/jobs/" + ident).json()
                        if job["status"] not in ("queued", "running"):
                            break
                        time.sleep(0.1)
                    assert job["status"] == "succeeded", job
                    page.locator("#refresh-jobs").click()
                    page.locator("#jobs .task").filter(has_text=ident).click()
                    expect(page.locator("#report-title")).to_contain_text("完成")
                    expect(page.locator("#metrics table")).to_be_visible()
                    return ident, job

                p = connect(phone)
                ident, job = submit(p, SNAPSHOT, snapshot_fixture())
                expect(p.locator("#metrics")).to_contain_text("陈旧或不完整")
                expect(p.locator("#metrics th").first).to_have_text("范围")
                expect(p.locator("#metrics th").nth(1)).to_have_text("状态")
                assert not job["result"]["receipt"]["live_market_prediction"]
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                p.screenshot(path=str(out / "audit-phone-snapshot-390.png"), full_page=False)
                with p.expect_download() as downloaded:
                    p.locator("#artifact").click()
                first = Path(downloaded.value.path()).read_bytes()
                assert hashlib.sha256(first).hexdigest() == job["result"]["receipt"]["artifact_sha256"]
                assert json.loads(first)["finalized_daily_research_eligible"] is False
                p.close()
                d = connect(desktop)
                d.locator('[data-tab="reports"]').click()
                d.locator("#jobs .task").filter(has_text=ident).click()
                expect(d.locator("#report-title")).to_contain_text(ident)
                expect(d.locator("#metrics")).to_contain_text("陈旧或不完整")
                d.screenshot(path=str(out / "audit-desktop-snapshot-1440.png"), full_page=False)
                ident2, job2 = submit(d, HISTORICAL, history_fixture(), STAGES[3])
                expect(d.locator("#metrics")).to_contain_text("未通过 / 未晋级")
                expect(d.locator("#metrics th").first).to_have_text("成本倍数")
                expect(d.locator("#artifact-info")).to_contain_text("2024-")
                assert d.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                d.screenshot(path=str(out / "audit-desktop-portfolio-1440.png"), full_page=False)
                report2 = api.get("/api/v1/jobs/" + ident2 + "/artifact").content
                proof2 = json.loads(report2)
                assert proof2["pre_holdout_calibration_approval"] is False
                assert all(x["counts"]["buy"] == 0 for x in proof2["variants"].values())
                assert hashlib.sha256(report2).hexdigest() == job2["result"]["receipt"]["artifact_sha256"]
                assert len(api.get("/api/v1/jobs").json()) == 2
                assert not errors, errors
                assert all(x.startswith(base + "/") for x in requests), requests
                browser.close()
            (out / "audit-receipt.json").write_text(
                json.dumps(
                    {
                        "synthetic_only": True,
                        "actual_server": True,
                        "phone_viewport": 390,
                        "desktop_viewport": 1440,
                        "snapshot_job": ident,
                        "snapshot_sha256": hashlib.sha256(first).hexdigest(),
                        "portfolio_job": ident2,
                        "portfolio_sha256": hashlib.sha256(report2).hexdigest(),
                        "source": "local fixtures",
                        "live_feed_enabled": False,
                        "job_count": 2,
                        "outside_loopback": 0,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
    finally:
        server.terminate()
        server.wait(timeout=15)
