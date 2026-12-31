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
parser.add_argument("--chromium", type=Path, help="Use installed Chromium instead of Windows Edge")
args = parser.parse_args()
args.out.mkdir(parents=True, exist_ok=True)
bridge = Studio2(args.workspace)
empty_html = _html(bridge.state())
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
    options = {"executable_path": str(args.chromium)} if args.chromium else {"channel": "msedge"}
    browser = p.chromium.launch(**options, headless=True)
    for width, height in ((1440, 983), (1024, 768)):
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content(empty_html)
        page.evaluate("(items)=>{catalog=items;ready=true;render()}", bridge.tool_catalog()["actions"])
        assert page.locator(".intro").is_visible()
        assert page.locator(".launch .cards button").count() == 4
        assert not page.locator(".value,svg.plot").count()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        page.screenshot(path=str(args.out / f"welcome-{width}.png"))
        page.locator(".research-panel button.link").click()
        assert page.locator('.runbar [data-action="task-history"]').is_visible()
        page.evaluate("go(0)")
        page.locator(".launch .cards button").nth(2).click()
        assert page.locator('.runbar [data-action="evidence-query"]').is_visible()
        page.close()
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content(render_file.read_text(encoding="utf-8"))
        page.locator(".cards section").first.wait_for()
        assert page.locator(".cards section").count() == 4
        assert page.locator("nav .main-nav").count() == 6
        assert page.locator("svg.plot").count() == 1
        assert page.get_by_text("样本甲", exact=False).count() >= 1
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
                "nav": 6,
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
        page.locator("#nav-toggle").click()
        actions = bridge.tool_catalog()["actions"]
        page.evaluate("(items)=>{catalog=items;render()}", actions)
        # Exercise the trading view using a local stub, never an exchange session.
        page.evaluate("""() => {
          window.calls=[];
          window.pywebview={api:{trading:async(mode,action)=>{
            window.calls.push([mode,action]);
            return {ok:true,data:{running:action==="start"||action==="quick",enabled:true,can_trade:true,
              uid_tail:"0123",instrument:"BTC-USDT-SWAP",available:"100",amount:"10",budget:"50",
              max_leverage:3,checked:1700000000,qty:"0",used:"0"}};
          }}};
          ready=true;go(2)
        }""")
        assert page.locator("[data-control=quick]").is_visible()
        page.locator("#trade-token").fill("demo-token")
        page.locator("[data-control=quick]").click()
        page.locator("[data-mode=live]").click()
        assert page.get_by_text("实盘入口 · 暂未开放").is_visible()
        assert page.locator("#trade-token,#trade-origin,[data-control=start],[data-control=connect]").count() == 0
        assert page.locator("#panel-paper").count() == 0
        page.evaluate("tradeRequest('start')")
        assert page.evaluate("window.calls") == [["demo", "quick"]]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        page.locator("[data-mode=demo]").click()
        page.locator("[data-control=pause]").click()
        assert page.evaluate("window.calls.at(-1)") == ["demo", "pause"]
        page.evaluate("ready=false;delete window.pywebview;tradeSwitch('demo')")
        page.locator("nav .main-nav").nth(3).click()
        assert page.locator(".tool-tabs [data-key]").count() == 3
        page.locator("input[data-field=lookback]").fill("12")
        assert page.locator("[data-field=csv]").count() == 1
        assert page.locator("[data-field=expression]").is_visible()
        assert page.locator(".runbar [data-action=backtest]").is_visible()
        page.evaluate('writeDraft("backtest","initial_cash","34567")')
        assert page.evaluate('submission("strategy-one").initial_cash') == "34567"
        chooser = page.get_by_label("策略工坊操作类型")
        original = page.evaluate('submission("strategy-one")')
        formula = page.locator("[data-field=expression]")
        assert formula.input_value() == "收盘价 > 均线(周期) 且 动量(5) > 0"
        formula.fill("收盘价 > 均线（周期） 且 动量（5） > 0")
        assert page.evaluate('submission("strategy-one")') == original
        page.get_by_label("策略模板", exact=True).select_option("1")
        assert page.evaluate('submission("strategy-one").expression') == "close > sma(p_period)"
        page.locator("[data-field=parameters]").fill("15")
        assert json.loads(page.evaluate('submission("strategy-one").parameters')) == {"p_period": 15}
        page.locator("[data-field=parameters]").fill("10")
        page.get_by_label("策略模板", exact=True).select_option("0")
        assert page.evaluate('submission("strategy-one")') == original
        chooser.select_option("strategy-grid")
        page.locator("[data-field=grid]").fill("5，10，20")
        assert json.loads(page.evaluate('submission("strategy-grid").grid')) == {"p_period": [5, 10, 20]}
        chooser.select_option("strategy-family")
        assert page.evaluate("""() => {
            const field=document.querySelector('[data-field=catalog]');
            return JSON.stringify(JSON.parse(formulaInput(field.value)))===JSON.stringify(JSON.parse(submission("strategy-family").catalog))
        }""")
        chooser.select_option("strategy-one")
        assert page.locator("input[data-field=lookback]").input_value() == "12"
        for action in ("backtest", "strategy-one"):
            result = bridge.run_action(action, page.evaluate("id=>submission(id)", action))
            assert result["ok"], result.get("error")
            page.evaluate("([id,r])=>{toolResults[id]=r;render()}", [action, result])
        assert page.locator(".paired .tool-result").count() == 2
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        other = page.locator("#curve-reading-strategy-one").inner_text()
        page.evaluate('inspectCurve("backtest",0)')
        assert "原始第 1 点" in page.locator("#curve-reading-backtest").inner_text()
        assert page.locator("#curve-reading-strategy-one").inner_text() == other
        page.screenshot(path=str(args.out / f"studio2-lab-{width}.png"), full_page=True)
        assert page.evaluate("""()=>!/[A-Za-z]/.test(document.querySelector(".paired").innerText)""")
        page.locator("[data-field=parameters]").fill("14")
        assert page.locator("#result-strategy-one").count() == 0
        assert page.locator("#result-backtest").count() == 1
        page.locator("input[data-field=lookback]").fill("13")
        assert page.locator(".paired .tool-result").count() == 0
        page.evaluate("go(2)")
        assert page.locator("#panel-paper .runbar button").count() == 3
        alias = page.locator("#panel-paper [data-field=alias]")
        alias.fill(f"demo{width}")
        for action in ("paper-create", "paper-status"):
            values = page.evaluate("id=>submission(id)", action)
            assert values["alias"] == f"demo{width}"
            result = bridge.run_action(action, values)
            assert result["ok"], result.get("error")
            page.evaluate("([id,r])=>{toolResults[id]=r;render()}", [action, result])
        assert page.locator("#panel-paper .tool-result").count() == 2
        page.evaluate('invalidateStatus("paper-events");render()')
        assert page.locator("#panel-paper .tool-result").count() == 1
        assert page.evaluate('!toolResults["paper-status"]')
        page.evaluate('writeDraft("paper-events","events","test-token")')
        alias.fill("different")
        assert page.locator("#panel-paper .tool-result").count() == 0
        assert page.evaluate('submission("paper-events").events') == ""
        page.evaluate("go(4)")
        page.locator("#panel-batch [data-field=alias]").fill("research")
        assert page.evaluate('submission("batch-export").alias') == "research"
        assert page.evaluate('submission("paper-status").alias') == "different"
        reachable = page.evaluate("""() => {
          const ids = new Set();
          for(const [i,groups] of Object.entries(workspaces)){
            go(Number(i));
            for(const [,key] of groups){
              if(key!=="settings")showTool(key);
              if(document.documentElement.scrollWidth>innerWidth+1)throw Error("overflow "+key);
              for(const option of document.querySelectorAll('.tool-head option'))ids.add(option.value);
              for(const button of document.querySelectorAll('.runbar [data-action]'))ids.add(button.dataset.action);
            }
          }
          return [...ids];
        }""")
        assert set(reachable) == set(actions)
        page.close()
    browser.close()
assert not errors, errors
(args.out / "render-receipt.json").write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")
print("Visual verification PASS: real synthetic engine outputs, exact HTML, 1440 and 1024 CSS viewports")
