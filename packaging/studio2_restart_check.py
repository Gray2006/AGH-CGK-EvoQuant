"""Exercise Chinese strategy editing and dashboard replay across two native processes."""

import json
import subprocess
import sys
import time
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

import webview

from evoquant.report import digest
from evoquant.studio2 import Studio2, _html


def session(root, phase):
    bridge = Studio2(root)
    window = webview.create_window("策略复验", html=_html(webview_runtime=True), js_api=bridge, width=1024, height=768)
    bridge._window = window
    errors = []
    completed = False

    def drive():
        nonlocal completed

        def wait(expression):
            until = time.monotonic() + 40
            while time.monotonic() < until:
                if window.evaluate_js(expression):
                    return
                time.sleep(0.1)
            raise RuntimeError(expression)

        try:
            window.events.loaded.wait(30)
            wait('ready && Boolean(catalog.replay) && Boolean(document.querySelector(".intro"))')
            if phase == "create":
                window.evaluate_js('go(3);preset("strategy-one","1");true')
                wait('document.querySelector("[data-field=expression]").value==="收盘价 > 均线(周期)"')
                window.evaluate_js("""let period=document.querySelector("[data-field=parameters]");
                    period.value="15";period.dispatchEvent(new Event("input"));
                    document.querySelector(".runbar [data-action=strategy-one]").click();true""")
                wait('!busy && toolResults["strategy-one"]?.result?.data?.verified===true')
                run = bridge.state()["tasks"][0]["run"]
                if not run.startswith("strategy-"):
                    raise RuntimeError("strategy record missing")
                (root / "expected.txt").write_text(run)
                # A newer task must not replace the selected report.
                window.evaluate_js('document.querySelector(".runbar [data-action=backtest]").click();true')
                wait("!busy && toolResults.backtest?.result?.data?.verified===true")
            elif phase == "damaged":
                wait('document.querySelector("[data-replay]")!==null')
                window.evaluate_js('document.querySelector("[data-replay]").click();true')
                wait(
                    '!busy && toolResults.replay?.ok===false && Boolean(document.querySelector("#result-replay .down"))'
                )
                if bridge.state()["tasks"][0]["status"] != "失败":
                    raise RuntimeError("modified report accepted")
            else:
                run = (root / "expected.txt").read_text()
                wait('document.querySelectorAll("[data-replay]").length===2')
                window.evaluate_js('document.querySelectorAll("[data-replay]")[1].click();true')
                wait(
                    '!busy && toolResults.replay?.result?.data?.verified===true && document.querySelector("#result-replay")!==null'
                )
                if (
                    window.evaluate_js("toolResults.replay.result.data.path") != run
                    or bridge.state()["tasks"][0]["run"] != run
                ):
                    raise RuntimeError("wrong report replayed")
                window.evaluate_js("""let sel=document.querySelector("[data-action=replay][data-field=run]");
                    sel.value="";sel.dispatchEvent(new Event("input"));true""")
                wait('!document.querySelector("#result-replay") && !toolResults.replay')
            if bridge.trading("live", "status")["ok"]:
                raise RuntimeError("unexpected live access")
            completed = True
        except Exception:  # noqa: BLE001 - propagate GUI thread failures to the parent
            errors.append(traceback.format_exc())
        finally:
            window.destroy()

    webview.start(drive, gui="edgechromium" if sys.platform == "win32" else None)
    if errors:
        raise RuntimeError(errors[0])
    if not completed:
        raise RuntimeError("native test window closed early")


def test_restart():
    with TemporaryDirectory() as temp:
        root = Path(temp)

        def launch(phase):
            subprocess.run([sys.executable, __file__, phase, temp], check=True, timeout=150)

        launch("create")
        report = root / (root / "expected.txt").read_text() / "report.json"
        checksum = digest(report.read_bytes())
        config = report.parent / "spec.json"
        spec = json.loads(config.read_text(encoding="utf8"))
        if int(spec["parameters"]["p_period"]) != 15 or spec["expression"] != "close > sma(p_period)":
            raise RuntimeError("strategy input mismatch")
        launch("replay")
        if digest(report.read_bytes()) != checksum:
            raise RuntimeError("source report changed")
        spec["parameters"]["p_period"] = "16"
        config.write_text(json.dumps(spec), encoding="utf8")
        launch("damaged")
        if digest(report.read_bytes()) != checksum:
            raise RuntimeError("failed replay modified source report")
        print(
            json.dumps(
                {
                    "platform": sys.platform,
                    "processes": 3,
                    "modified_input_rejected": True,
                    "verified": True,
                    "report_sha256": checksum,
                    "execution_enabled": False,
                }
            )
        )


if __name__ == "__main__":
    if len(sys.argv) == 1:
        test_restart()
    else:
        session(Path(sys.argv[2]), sys.argv[1])
