"""Real loopback Chromium, phone/desktop viewport checks of an explicitly declared closed date."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from playwright.sync_api import expect, sync_playwright

from evoquant.online import initialize
from evoquant.session_clock import SCHEMA


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    root, out = args.workspace.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    initialize(root)
    token = (root / "owner.token").read_text(encoding="ascii").strip()
    now = datetime.now(UTC)
    day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    calendar_path = out / "synthetic-calendar.json"
    # Cover the boundary around midnight to avoid a time-race in this synthetic acceptance run.
    days = [(day + timedelta(days=n)).isoformat() for n in (-1, 0, 1)]
    calendar_path.write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "market": "CN_A",
                "source": "synthetic closed-date UI fixture",
                "known_at": (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "first_day": days[0],
                "last_day": days[-1],
                "sessions": [{"date": d, "intervals": []} for d in days],
            }
        ),
        encoding="utf-8",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    errors = []
    with (out / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "evoquant",
                "online-serve",
                "--workspace",
                str(root),
                "--port",
                str(port),
                "--session-calendar",
                str(calendar_path),
            ],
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
                    raise RuntimeError("actual gateway failed to start")
                assert api.get("/api/v1/catalog").json()["session_calendar_configured"]
                with sync_playwright() as pw:
                    executable = os.environ.get("EVO_CHROMIUM")
                    channel = os.environ.get("EVO_BROWSER_CHANNEL")
                    browser = pw.chromium.launch(
                        headless=True,
                        **({"executable_path": executable} if executable else {"channel": channel} if channel else {}),
                    )
                    try:
                        for label, width, height in (("phone", 390, 844), ("desktop", 1280, 800)):
                            context = browser.new_context(
                                viewport={"width": width, "height": height},
                                is_mobile=label == "phone",
                                has_touch=label == "phone",
                            )
                            page = context.new_page()
                            page.on("pageerror", lambda e: errors.append(str(e)))
                            page.goto(base)
                            page.locator("#token").fill(token)
                            page.locator("#connect").click()
                            expect(page.locator("#connection")).to_have_text("已连接")
                            page.locator('[data-tab="quote"]').click()
                            expect(page.locator("#fetch-quote")).to_be_disabled()
                            page.locator("#read-quote").click()
                            result = page.locator("#quote-result")
                            expect(result).to_contain_text("休市日")
                            expect(result).to_contain_text("未获取行情")
                            expect(result).to_contain_text("不能作为当前交易时段")
                            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                            page.screenshot(path=str(out / f"calendar-{label}.png"))
                            context.close()
                    finally:
                        browser.close()
            assert not errors, errors
            (out / "receipt.json").write_text(
                json.dumps(
                    {
                        "calendar": "synthetic",
                        "provider_enabled": False,
                        "phone_view": "pass",
                        "desktop_view": "pass",
                        "javascript_errors": errors,
                    }
                ),
                encoding="utf-8",
            )
            print("Loopback synthetic closed-date phone and desktop UI PASS")
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    main()
