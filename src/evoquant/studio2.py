"""Experimental, additive HTML Studio; keeps the original desktop and prototype untouched."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from . import __version__
from . import desktop_service as svc
from .dashboard import MARKETS, Snapshot, backtest_snapshot, portfolio_snapshot
from .data import FIELDS
from .desktop_task_log import DesktopTaskLog
from .engine import Config
from .market import mechanism_fixtures
from .portfolio import DSL_SCHEMA, SCHEMA, load_portfolio
from .report import digest, encoded
from .studio2_tools import ACTIONS, LocalTools, visible_result

PAGES = {
    "dashboard": "dashboard_tab",
    "data": "data_tab",
    "live": "live_tab",
    "paper": "paper_tab",
    "history-paper": "history_paper_tab",
    "simulation": "sim_tab",
    "strategy": "strategy_tab",
    "portfolio": "portfolio_tab",
    "rolling": "rolling_tab",
    "transfer": "transfer_tab",
    "cgk": "cgk_tab",
    "swap": "swap_tab",
    "vps": "vps_tab",
    "batch": "batch_tab",
    "history": "history_tab",
    "settings": "help_tab",
}
RUN_ID = re.compile(r"(?:backtest|portfolio)-[0-9a-f]{32}\Z")
HTML_PATH = Path(__file__).with_name("studio2.html")


def _safe_scope(scope: str) -> str:
    if scope not in MARKETS:
        raise ValueError("未知报告市场")
    return scope


def _write_demo_portfolio(folder: Path) -> Path:
    """Four plainly synthetic, synchronized assets; all prices are exact cents.

    Not tied to any security, market-specific rules or profitability expectation.
    """
    folder.mkdir(parents=True, exist_ok=False)
    assets = []
    for j in range(4):
        rows = [",".join(FIELDS)]
        price = D(55 + j * 25)
        for i in range(180):
            day = date(2020, 1, 1) + timedelta(days=i)
            # Fixed deterministic paths with distinct phases and a final active spell.
            delta = D(((i // (8 + j) + j) % 4 - 1) * (j + 1) + i % 3 - 1) / 20
            if i >= 165:
                delta = D(j + 1) / 20
            closing = max(D(10), (price + delta).quantize(D("0.01")))
            rows.append(f"{day},{price},{closing},100000,1")
            price = closing
        path = folder / f"demo-{j}.csv"
        raw = ("\n".join(rows) + "\n").encode()
        path.write_bytes(raw)
        assets.append(
            {
                "symbol": f"DEMO-{chr(65 + j)}",
                "csv": path.name,
                "sha256": digest(raw),
                "weight": "0.20",
                "strategies": [
                    {"weight": "1", "spec": {"schema": DSL_SCHEMA, "expression": "close > sma(5)", "parameters": {}}}
                ],
            }
        )
    manifest = folder / "manifest.json"
    manifest.write_bytes(
        encoded(
            {
                "schema": SCHEMA,
                "currency": "CNY",
                "config": asdict(Config(initial_cash="100000", max_allocation="0.85", max_drawdown="0.10")),
                "max_asset_weight": "0.25",
                "rebalance_every": 1,
                "risk_lookback": 20,
                "allocation_mode": "fixed",
                "assets": assets,
            }
        )
    )
    return manifest


@dataclass(frozen=True)
class StudioRecord:
    snapshot: Snapshot
    changes: dict
    sparks: tuple


def _sparks(curve, portfolio=False):
    points = curve[-32:]
    series = [[], [], [], []]
    for row in points:
        e = D(row["equity_minor"] if portfolio else row["equity"])
        cash = D(row["cash_minor"] if portfolio else row["cash"])
        available = cash if portfolio else D(row.get("available_cash", cash))
        if portfolio:
            e /= 100
            cash /= 100
            available /= 100
        for line, value in zip(series, (e, e - cash, available, D(row["drawdown"])), strict=True):
            line.append(str(value))
    return tuple(tuple(line) for line in series)


def _backtest_record(output: dict) -> StudioRecord:
    snapshot = backtest_snapshot(output)
    curve = output["results"]["trend"]["curve"]
    change = D(curve[-1]["close"]) / D(curve[-2]["close"]) - 1 if len(curve) > 1 else None
    return StudioRecord(
        snapshot,
        {snapshot.rows[0][0]: str(change) if change is not None else None} if snapshot.rows else {},
        _sparks(curve),
    )


def _portfolio_with_prices(output: dict, *, artificial: bool = False) -> StudioRecord:
    snapshot = portfolio_snapshot(output)
    manifest_path = output["path"] / "manifest.json"
    # Exact prices from the same frozen files; never infer from rounded weights.
    # Exact historical reports retain their original contract; new runs
    # already passed the v2 integrity gate before rendering.
    manifest, assets, _, _ = load_portfolio(manifest_path, legacy="research_contract" not in output["report"])
    if manifest != output["report"]["manifest"]:
        raise ValueError("冻结组合来源不一致")
    marks = {a.symbol: a.snapshot.bars[-1].close for a in assets}
    rows = tuple((n, q, marks[n], q * marks[n], w) for n, q, _, _, w in snapshot.rows)
    if sum((row[3] for row in rows), D(0)) != snapshot.holdings:
        raise ValueError("期末价格与已复验持仓总额不一致")
    changes = {
        a.symbol: str(a.snapshot.bars[-1].close / a.snapshot.bars[-2].close - 1)
        for a in assets
        if len(a.snapshot.bars) > 1
    }
    return StudioRecord(
        replace(snapshot, rows=rows, source="人工演示 · 四个合成标的" if artificial else snapshot.source),
        changes,
        _sparks(output["report"]["results"]["base"]["curve"], portfolio=True),
    )


def _view(record: StudioRecord) -> dict:
    snap = record.snapshot
    # Preserve exact accounting as decimal text; the front end draws only from JSON.
    data = asdict(snap)
    for name in (
        "equity",
        "cash",
        "holdings",
        "available",
        "drawdown",
        "exposure",
        "gross_limit",
        "concentration",
        "single_limit",
        "drawdown_limit",
    ):
        data[name] = str(data[name]) if data[name] is not None else None
    data["rows"] = [
        [n, str(q), str(mark) if mark is not None else None, str(value), str(w)] for n, q, mark, value, w in snap.rows
    ]
    data["series"] = [[key, [[day, str(r)] for day, r in points]] for key, points in snap.series]
    data["daily_changes"] = record.changes
    data["sparks"] = record.sparks
    return data


class Studio2:
    """Typed local bridge; normal research stays in one WebView2 window."""

    def __init__(self, workspace: Path):
        self._workspace = workspace.expanduser().resolve()
        self._workspace.mkdir(parents=True, exist_ok=True)
        self._snapshots: dict[str, StudioRecord] = {}
        self._tasks: deque[dict] = deque(maxlen=6)
        self._state_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._native_process = None
        self._window = None
        from .vps_trading import Connections

        self._tools = LocalTools(self._workspace)
        self._market_feed = None
        self._task_log = DesktopTaskLog(self._workspace)
        self._connections = Connections()

    def trading(self, mode, action, origin="", token="", confirm=""):
        if mode != "demo":
            return {"ok":False,"error":"本版本实盘入口未开放"}
        return self._connections.request(mode, action, origin, token, confirm)

    def state(self) -> dict:
        warning = ""
        try:
            tasks = self._task_log.recent()
        except (OSError, ValueError, sqlite3.Error):
            # Keep the application and existing result views available. Do not repair
            # or silently replace a user's unreadable history database.
            warning = "持久任务记录暂不可读取；未覆盖原记录"
            with self._state_lock:
                tasks = [dict(task) for task in self._tasks]
        with self._state_lock:
            return {
                "version": __version__,
                "snapshots": {scope: _view(snap) for scope, snap in self._snapshots.items()},
                "tasks": tasks,
                "task_history_warning": warning,
            }

    def _begin_task(self, operation, title, task):
        ident = self._task_log.begin(operation, title)
        with self._state_lock:
            self._tasks.appendleft(task)
        return ident

    def _finish_task(self, ident, task, *, success, run_id=None):
        try:
            self._task_log.finish(ident, success=success, run_id=run_id)
        except (OSError, ValueError, sqlite3.Error):
            with self._state_lock:
                task.update(status="待核对", detail="本地操作已返回，但任务完成回执写入失败；不会自动重跑")
            return "任务完成回执未写入；已有报告保留，请另行复验"
        with self._state_lock:
            task.update(status="完成" if success else "失败",
                        detail="本地操作已返回；报告与收益状态须另行复验" if success else "未接受此次新结果")
        return ""

    def _known_run(self, output):
        path = output.get("path") if isinstance(output, dict) else None
        if isinstance(path, Path):
            try:
                return self._tools._run_path(path.name).name if path.parent.resolve() == self._workspace else None
            except (OSError, ValueError):
                return None
        return None

    def _execute(self, title, action, operation):
        if not self._run_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有研究执行中，请等待该项完成。"}
        task = {"title": title, "status": "运行中", "detail": "本地引擎 · 尚无结果"}
        ident = None
        try:
            ident = self._begin_task(operation, title, task)
            record = action()
            scope = record.snapshot.market
            with self._state_lock:
                self._snapshots[scope] = record
            warning = self._finish_task(ident, task, success=True, run_id=record.snapshot.run)
            return {"ok": True, "scope": scope, **({"message": warning} if warning else {})}
        except Exception as exc:  # noqa: BLE001
            if ident is not None:
                self._finish_task(ident, task, success=False)
            return {"ok": False, "error": str(exc)[:400]}
        finally:
            self._run_lock.release()

    def demo(self, scope: str) -> dict:
        try:
            _safe_scope(scope)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}

        def run():
            if scope == "PORTFOLIO":
                manifest = _write_demo_portfolio(self._workspace / f"studio2-demo-{uuid4().hex}")
                return _portfolio_with_prices(svc.portfolio_experiment(self._workspace, manifest), artificial=True)
            if scope == "GENERIC":
                return _backtest_record(svc.backtest(self._workspace, None, None, Config(), 20))
            profile, raw = mechanism_fixtures(180)[scope]
            folder = self._workspace / f"studio2-demo-{uuid4().hex}"
            folder.mkdir()
            (folder / "market.csv").write_bytes(raw)
            (folder / "profile.json").write_bytes(encoded(profile.__dict__))
            output = svc.backtest(
                self._workspace, folder / "market.csv", folder / "profile.json", Config(initial_cash="1000000"), 20
            )
            return _backtest_record(output)

        return self._execute(MARKETS[scope] + " · 人工演示", run, "demo")

    def reports(self) -> list:
        # Only known immediate run directories; no arbitrary paths exposed.
        candidates = []
        for path in self._workspace.iterdir():
            if (
                not RUN_ID.fullmatch(path.name)
                or path.is_symlink()
                or not path.is_dir()
                or path.resolve().parent != self._workspace
            ):
                continue
            candidates.append((path.stat().st_mtime, path.name))
        return [name for _, name in sorted(candidates, reverse=True)[:100]]

    def replay(self, run_id: str) -> dict:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            return {"ok": False, "error": "请选择本工作目录的明确报告"}
        path = self._workspace / run_id
        if path.is_symlink() or not path.is_dir() or path.resolve().parent != self._workspace:
            return {"ok": False, "error": "报告路径无效"}

        def run():
            if run_id.startswith("backtest-"):
                return _backtest_record(svc.reopen(path))
            return _portfolio_with_prices(svc.reopen_portfolio(path))

        return self._execute("历史报告复验", run, "replay")

    def fund_preference(self, choice=None):
        from .automatic_market import PREFERENCES

        path = self._workspace / "simulation-risk.txt"
        with self._state_lock:
            if choice is None:
                try:
                    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32:
                        return ""
                    value = path.read_text(encoding="utf-8")
                    return value if value in PREFERENCES else ""
                except (OSError, UnicodeError):
                    return ""
            if not isinstance(choice, str) or (choice and choice not in PREFERENCES):
                raise ValueError("风险偏好无效")
            temp = self._workspace / f".risk-{uuid4().hex}"
            with temp.open("x", encoding="utf-8") as handle:
                handle.write(choice)
            temp.replace(path)
            return choice

    def daily_fund(self, preference):
        from .fund_daily import daily_accounts

        if self._market_feed is None or preference != self.fund_preference() or not preference:
            return {"choice": preference, "status": "等待偏好保存或行情连接"}
        try:
            return {"choice": preference, "accounts": daily_accounts(self._workspace, preference, self._market_feed)}
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            return {"choice": preference, "status": "账本或持仓行情校验异常，已暂停推进"}

    def automatic_fund(self, preference):
        from .automatic_market import PREFERENCES

        if not isinstance(preference, str) or preference not in PREFERENCES:
            return {"ok": False, "error": "请选择风险偏好"}
        return self.allocation_preview(None, None, None, preference)

    def allocation_preview(self, symbols, cash, tier, preference=None):
        from .automatic_market import allocation

        if self._market_feed is None or not self._run_lock.acquire(blocking=False):
            return {"ok": False, "error": "离线或研究任务进行中，请稍后再试"}
        try:
            return allocation(self._market_feed, symbols, cash, tier, preference=preference)
        except (ValueError, KeyError, OSError, TypeError, ArithmeticError) as exc:
            return {"ok": False, "error": str(exc) if any("\u4e00" <= c <= "\u9fff" for c in str(exc)) else "组合数据未通过校验"}
        finally:
            self._run_lock.release()

    def market_quote(self, symbol):
        if self._market_feed is None:
            return {"error": "离线模式"}
        from .market_sources import display_quote

        result = display_quote(self._market_feed, symbol)
        return {k: v for k, v in result.items() if k != "token"}

    def tool_catalog(self) -> dict:
        return {"onlineMarket": self._market_feed is not None, "actions": self._tools.specs(), "runs": self._tools.runs(), "updates": self._tools.update_status()}

    def startup_update(self) -> dict:
        # Only if persistent preview settings were explicitly enabled.
        if not self._run_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            return self._tools.check_update(automatic=True)
        finally:
            self._run_lock.release()

    def choose_file(self, action, field) -> dict:
        # Only an actual OS picker may mint a token. JS cannot submit paths.
        if self._run_lock.locked():
            return {"ok": False, "error": "计算进行中，请等待"}
        try:
            return self._tools.choose(self._window, action, field)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)[:400]}

    def run_action(self, action, values) -> dict:
        if not isinstance(action, str) or action not in ACTIONS:
            return {"ok": False, "error": "未知操作"}
        if not self._run_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有研究执行中，请等待"}
        task = {"title": ACTIONS[action].title, "status": "运行中", "detail": "本地操作"}
        ident = None
        try:
            if action not in {"task-history", "quote-poll"}:
                ident = self._begin_task(action, ACTIONS[action].title, task)
            source = None
            if self._market_feed and any(f.key == "csv" and not f.required for f in ACTIONS[action].fields):
                values = dict(values)
                symbol = values.pop("market_symbol", "")
                source = self._market_feed.poll(symbol)
                if not source.get("token"):
                    raise ValueError(source.get("error", "缺少近期有效日线，无法运行研究"))
                values["csv"] = source["token"]
                values.pop("profile", None)
            output = self._tools.execute(action, values)
            # Update the dashboard only from verified continuous reports.
            record = None
            if isinstance(output, dict) and output.get("verified") is True:
                if isinstance(output.get("results"), dict) and "trend" in output["results"]:
                    dashboard = output
                    if source:
                        dashboard = {
                            **output,
                            "identity": {"instrument": symbol, "currency": source["currency"], "market": "GENERIC"},
                            "source": f"{symbol} · 雅虎财经日线 · 通用模拟规则",
                        }
                    record = _backtest_record(dashboard)
                elif (
                    isinstance(output.get("report"), dict)
                    and output["report"].get("schema") == "evoquant.portfolio-report/1"
                ):
                    record = _portfolio_with_prices(output)
            if source and action == "preview":
                output["market"] = f"{symbol} · 在线日线 · 通用模拟规则"
            payload = visible_result(output)
            if source:
                payload["market_source"] = f"{symbol} · 日线截至 {source['through']} · 通用模拟规则"
            with self._state_lock:
                if record:
                    self._snapshots[record.snapshot.market] = record
            runs = self._tools.runs()
            warning = self._finish_task(ident, task, success=True, run_id=self._known_run(output)) if ident else ""
            return {
                "ok": True,
                "tool": ACTIONS[action].tool,
                "action": action,
                "result": payload,
                "runs": runs,
                **({"journal_warning": warning} if warning else {}),
            }
        except Exception as exc:  # noqa: BLE001
            if ident is not None:
                self._finish_task(ident, task, success=False)
            return {"ok": False, "error": str(exc)[:400]}
        finally:
            self._run_lock.release()

    def native(self, key: str) -> dict:
        if key != "dashboard":
            return {"ok": False, "error": "正常工具已集成至本窗口；仅保留明确原版回滚入口"}
        with self._state_lock:
            if self._native_process is not None and self._native_process.poll() is None:
                return {"ok": False, "error": "高级工具窗口已打开，请在该窗口操作或先关闭它。"}
            cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "evoquant.studio2"]
            # Full allowlist, no shell, and always offline to avoid surprise update/network requests.
            cmd += ["--workspace", str(self._workspace), "--native-page", key]
            try:
                self._native_process = subprocess.Popen(cmd)
            except OSError as exc:
                return {"ok": False, "error": str(exc)[:400]}
        return {"ok": True, "message": "独立原生工具窗口已打开；此处可复验其本地报告。"}


def _native_window(workspace: Path, key: str) -> int:
    import tkinter as tk

    from .desktop import Workbench

    root = tk.Tk()
    app = Workbench(root, workspace, offline=True)
    app.tabs.select(getattr(app, PAGES[key]))
    root.mainloop()
    return 0


def _html(state=None, *, webview_runtime=False) -> str:
    html = HTML_PATH.read_text(encoding="utf-8")
    if webview_runtime:
        # pywebview 6 evaluates bridge callbacks using eval. Only local trusted
        # HTML has this additional permission; all network/form/object sources
        # remain disabled, and user values are always escaped before DOM insert.
        html = html.replace("script-src 'unsafe-inline';", "script-src 'unsafe-inline' 'unsafe-eval';", 1)
    if state is not None:
        # Export visual QA snapshot from actual engine; script-safe JSON.
        literal = json.dumps(state, ensure_ascii=True).replace("<", "\\u003c")
        html = html.replace("/*STATE*/ null", literal, 1)
    return html


def _capture_native_webview(window, path: Path):
    """Use CoreWebView2 CapturePreviewAsync on the actual control/UI thread."""
    from io import BytesIO

    from Microsoft.Web.WebView2.Core import CoreWebView2CapturePreviewImageFormat
    from PIL import Image
    from System import Action
    from System.IO import MemoryStream

    started = threading.Event()
    box = {}

    def walk(control):
        if str(control.GetType().FullName).endswith(".WebView2"):
            return control
        for child in control.Controls:
            found = walk(child)
            if found is not None:
                return found
        return None

    def begin():
        try:
            control = walk(window.native)
            if control is None or control.CoreWebView2 is None:
                raise RuntimeError("未找到初始化后的 WebView2 控件")
            stream = MemoryStream()
            box["stream"] = stream
            box["task"] = control.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, stream)
        except Exception as exc:  # noqa: BLE001
            box["error"] = repr(exc)
        finally:
            started.set()

    # Start on UI thread, wait on smoke worker; never block the UI message pump.
    window.native.BeginInvoke(Action(begin))
    if not started.wait(10):
        raise RuntimeError("实际 WebView2 截图请求超时")
    if "error" in box:
        raise RuntimeError(box["error"])
    task, stream = box["task"], box["stream"]
    try:
        if not task.Wait(15000):
            raise RuntimeError("实际 WebView2 图像捕捉超时")
        raw = bytes(stream.ToArray())
        with Image.open(BytesIO(raw)) as im:
            colors = im.convert("RGB").getcolors(maxcolors=256)
            if im.width < 600 or im.height < 300 or (colors is not None and len(colors) < 30):
                raise ValueError("实际 WebView2 图像为空白或尺寸不足")
        path.write_bytes(raw)
    finally:
        stream.Dispose()


def _webview_smoke(
    window, receipt: Path, screenshot: Path | None, result: list, bridge: Studio2, with_cgk=False
) -> None:
    """Real native WebView2 test, not a browser-rendered mock."""

    def expect_js(script, seconds=45):
        limit = time.monotonic() + seconds
        last = None
        while time.monotonic() < limit:
            try:
                last = window.evaluate_js(script)
                if last:
                    return last
            except Exception as exc:  # noqa: BLE001
                last = type(exc).__name__ + ": " + str(exc)[:180]
            time.sleep(0.1)
        raise AssertionError(f"DOM assertion timed out: {script}; last={last}")

    try:
        window.events.loaded.wait(40)
        expect_js("Boolean(ready && window.pywebview && window.pywebview.api)")
        expect_js('document.querySelectorAll(".cards section").length === 4 && !S()')
        window.evaluate_js('document.querySelector("[data-scope=PORTFOLIO]").click(); true')
        window.evaluate_js(
            'Array.from(document.querySelectorAll("button")).find(x=>x.textContent==="人工演示").click(); true'
        )
        expect_js(
            '!busy && market==="PORTFOLIO" && state.snapshots.PORTFOLIO && document.querySelectorAll(".holdings-panel tbody tr").length===4'
        )
        expect_js('document.querySelector(".value").textContent === money(state.snapshots.PORTFOLIO.equity)')
        expect_js(
            'document.querySelectorAll("nav .main-nav").length===6 && document.querySelectorAll("svg.plot").length===1'
        )
        expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        window.evaluate_js('document.querySelector("#nav-toggle").click(); true')
        expect_js(
            'document.querySelectorAll("nav [data-subtool]").length===15 && '
            'new Set([...document.querySelectorAll("nav [data-subtool]")].map(x=>x.dataset.subtool)).size===15 && '
            'document.querySelector("nav [data-subtool=company]")!==null'
        )
        window.evaluate_js('document.querySelector("#nav-toggle").click(); true')
        expect_js('document.querySelectorAll("nav [data-subtool]").length===0')
        window.evaluate_js('document.querySelector("[data-scope=CN_A]").click(); true')
        expect_js('!S() && !document.querySelector(".value") && Boolean(document.querySelector(".intro"))')
        window.evaluate_js('document.querySelector("[data-scope=PORTFOLIO]").click(); true')
        expect_js('document.querySelectorAll(".holdings-panel tbody tr").length===4')
        if screenshot:
            if sys.platform != "win32":
                raise ValueError("实际原生窗口截图仅在 Windows 验收")
            _capture_native_webview(window, screenshot)
        # Actual unified operations run through JS -> allowlisted bridge, not subprocess.
        window.evaluate_js('document.querySelectorAll("nav .main-nav")[1].click(); true')
        expect_js(
            'selectedTool==="data" && document.querySelector(".runbar button[data-action=preview]")!==null && document.querySelectorAll("nav [data-subtool]").length===0 && document.querySelector("option[value=quote-poll]")!==null'
        )
        window.evaluate_js('document.querySelector(".runbar button[data-action=preview]").click(); true')
        expect_js("!busy && toolResults.preview && toolResults.preview.ok && toolResults.preview.result.rows.length>0")
        # Company analysis is a new real native action, not merely a navigation label.
        company_input = bridge._workspace / f"native-company-{uuid4().hex}.json"
        company_input.write_bytes(encoded({
            "schema": "evoquant.company-input/1", "dataset_kind": "synthetic",
            "as_of": "2025-05-01T12:00:00Z",
            "company": {"symbol": "DEMO", "name": "人工验收公司", "exchange": "SYNTHETIC",
                        "currency": "CNY", "available_at": "2020-01-01T00:00:00Z", "source": "人工验收"},
            "annual": [
                {"period_start": "2023-01-01", "period_end": "2023-12-31", "available_at": "2024-04-20T08:00:00Z",
                 "source": "人工验收", "currency": "CNY", "revenue": 100, "net_income": 10},
                {"period_start": "2024-01-01", "period_end": "2024-12-31", "available_at": "2025-04-20T08:00:00Z",
                 "source": "人工验收", "currency": "CNY", "revenue": 120, "net_income": 12},
            ], "market": [],
        }))
        company_token = bridge._tools._register_selection("company-analysis", "company_input", company_input)["token"]
        window.evaluate_js('showTool("company"); true')
        expect_js('selectedTool==="company" && document.querySelector(".runbar button[data-action=company-analysis]")!==null')
        window.evaluate_js(f'writeDraft("company-analysis","company_input","{company_token}"); true')
        window.evaluate_js('document.querySelector(".runbar button[data-action=company-analysis]").click(); true')
        expect_js(
            '!busy && toolResults["company-analysis"]?.ok && '
            'toolResults["company-analysis"].result.data.report.metrics.revenue_growth.value===0.2 && '
            'toolResults["company-analysis"].result.data.report.source_verified===false && '
            'document.querySelector(".result-table").textContent.includes("人工验收公司")'
        )
        expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        window.evaluate_js('document.querySelectorAll("nav .main-nav")[3].click(); true')
        expect_js(
            'selectedTool==="simulation" && document.querySelector("input[data-field=lookback]")!==null && document.querySelectorAll(".tool-tabs [data-key]").length===3 && !document.querySelector("#subnav-1")'
        )
        window.evaluate_js(
            'let x=document.querySelector("input[data-field=lookback]"); x.value="12"; x.dispatchEvent(new Event("input")); true'
        )
        window.evaluate_js('showTool("data"); showTool("simulation"); true')
        expect_js('document.querySelector("input[data-field=lookback]").value==="12"')
        window.evaluate_js('document.querySelector(".runbar button[data-action=backtest]").click(); true')
        expect_js(
            '!busy && selectedTool==="simulation" && toolResults.backtest && toolResults.backtest.ok && toolResults.backtest.result.data.verified===true'
        )
        expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        expect_js('document.querySelector("[data-curve-point=backtest]")!==null')
        window.evaluate_js(
            'let slider=document.querySelector("[data-curve-point=backtest]"); slider.value="0"; slider.dispatchEvent(new Event("input")); true'
        )
        expect_js('document.querySelector("#curve-reading-backtest").textContent.includes("原始第 1 点")')
        if screenshot:
            _capture_native_webview(window, screenshot.with_name(screenshot.stem + "-workspace.png"))
        # Verify primary modules in the same actual rendered work area.
        for tool, action in (
            ("rolling", "rolling"),
            ("portfolio", "portfolio"),
            ("vps", "vps-spot"),
            ("swap", "swap"),
            ("paper", "paper-create"),
        ):
            window.evaluate_js(f'showTool("{tool}"); selectAction("{action}"); true')
            expect_js(
                f'selectedTool==="{tool}" && document.querySelector(".runbar button[data-action={action}]")!==null'
            )
            window.evaluate_js(f'document.querySelector(".runbar button[data-action={action}]").click(); true')
            expect_js(f'!busy && toolResults["{action}"] && toolResults["{action}"].ok', 120)
            expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        # Synthetic local input uses a host-issued test picker token; no external account or OS chooser.
        from .account_reconcile import demo as demo_account

        fixture = demo_account(bridge._workspace / f"native-account-fixture-{uuid4().hex}")
        token = bridge._tools._register_selection("vps-reconcile", "account_manifest", Path(fixture["manifest"]))[
            "token"
        ]
        window.evaluate_js('showTool("vps"); selectAction("vps-reconcile"); true')
        expect_js('document.querySelector(".runbar button[data-action=vps-reconcile]")!==null')
        window.evaluate_js(f'writeDraft("vps-reconcile","account_manifest","{token}"); true')
        window.evaluate_js('document.querySelector(".runbar button[data-action=vps-reconcile]").click(); true')
        expect_js(
            '!busy && toolResults["vps-reconcile"]?.ok && toolResults["vps-reconcile"].result.data.status==="locally_reconciled" && '
            'toolResults["vps-reconcile"].result.data.report.equity_change==="111" && '
            'document.querySelector(".result-table").textContent.includes("外部净资金流")'
        )
        expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        # Standalone financial cognition does not depend on optional general CGK.
        cognition = bridge._workspace / f"native-finance-{uuid4().hex}.json"
        cognition.write_bytes(encoded({
            "schema": "evoquant.financial-cognition-input/1", "dataset_kind": "synthetic",
            "request": {"market":"CN_A","instrument":"DEMO","horizon_minutes":1440,
                        "as_of":"2025-01-03T08:00:00Z","matures_at":"2025-01-06T08:00:00Z",
                        "phase":"training","regime":"unknown"},
            "risk": {"data_health":"missing","liquidity":"unknown","risk_budget_ok":False,"estimated_cost_bps":5},
            "evidence": [], "experts": [],
        }))
        finance_token = bridge._tools._register_selection("financial-cognition", "cognition_input", cognition)["token"]
        window.evaluate_js('showTool("cgk"); selectAction("financial-cognition"); true')
        expect_js('document.querySelector(".runbar button[data-action=financial-cognition]")!==null')
        window.evaluate_js(f'writeDraft("financial-cognition","cognition_input","{finance_token}"); true')
        window.evaluate_js('document.querySelector(".runbar button[data-action=financial-cognition]").click(); true')
        expect_js(
            '!busy && toolResults["financial-cognition"]?.ok && '
            'toolResults["financial-cognition"].result.data.report.disposition==="abstain" && '
            'toolResults["financial-cognition"].result.data.report.model_calls===0 && '
            'document.querySelector(".result-table").textContent.includes("data_missing")'
        )
        expect_js("document.documentElement.scrollWidth <= innerWidth+1")
        if with_cgk:
            window.evaluate_js('showTool("cgk"); selectAction("learn"); true')
            expect_js('selectedTool==="cgk" && document.querySelector("input[data-field=budget]")!==null')
            window.evaluate_js(
                'let x=document.querySelector("input[data-field=budget]"); x.value="2"; x.dispatchEvent(new Event("input")); true'
            )
            window.evaluate_js('document.querySelector(".runbar button[data-action=learn]").click(); true')
            expect_js(
                "!busy && toolResults.learn && toolResults.learn.ok && "
                "toolResults.learn.result.data.report.new_training_backtests===2 && "
                "toolResults.learn.result.data.report.model_calls===0"
            )
            window.evaluate_js(
                'let x=document.querySelector("input[data-field=budget]"); x.value="0"; x.dispatchEvent(new Event("input")); true'
            )
            window.evaluate_js('document.querySelector(".runbar button[data-action=learn]").click(); true')
            expect_js(
                "!busy && toolResults.learn && toolResults.learn.ok && "
                "toolResults.learn.result.data.report.new_training_backtests===0 && "
                "toolResults.learn.result.data.report.model_calls===0"
            )
        if with_cgk:
            window.evaluate_js('showTool("strategy"); selectAction("strategy-family"); true')
            expect_js('document.querySelector(".runbar button[data-action=strategy-family]")!==null')
            window.evaluate_js('document.querySelector(".runbar button[data-action=strategy-family]").click(); true')
            expect_js('!busy && toolResults["strategy-family"]?.ok', 120)
            window.evaluate_js('selectAction("learn-family"); true')
            expect_js('document.querySelector(".runbar button[data-action=learn-family]")!==null')
            window.evaluate_js(
                'writeDraft("learn-family","run",toolResults["strategy-family"].result.data.path); '
                'writeDraft("learn-family","learn_mode","人工数据训练失败诊断"); '
                'writeDraft("learn-family","budget","3"); true'
            )
            window.evaluate_js('document.querySelector(".runbar button[data-action=learn-family]").click(); true')
            expect_js(
                '!busy && toolResults["learn-family"]?.ok && toolResults["learn-family"].result.data.new_gate_receipts===3 && '
                'toolResults["learn-family"].result.data.model_calls===0 && '
                'toolResults["learn-family"].result.data.generalization_verified===false',
                120,
            )
            window.evaluate_js('writeDraft("learn-family","budget","0"); true')
            window.evaluate_js('document.querySelector(".runbar button[data-action=learn-family]").click(); true')
            expect_js(
                '!busy && toolResults["learn-family"]?.ok && toolResults["learn-family"].result.data.new_gate_receipts===0',
                120,
            )
        window.evaluate_js('document.querySelectorAll("nav .main-nav")[5].click(); selectAction("replay"); true')
        expect_js('selectedTool==="history" && document.querySelector("select[data-field=run]")!==null')
        window.evaluate_js(
            'let selector=document.querySelector("select[data-field=run]"); selector.value=state.snapshots.GENERIC.run; selector.dispatchEvent(new Event("input")); true'
        )
        window.evaluate_js('document.querySelector(".runbar button[data-action=replay]").click(); true')
        expect_js(
            '!busy && selectedTool==="history" && toolResults.replay && toolResults.replay.ok && toolResults.replay.result.data.verified===true'
        )
        # Actual rendered task-history query is read-only and survives a new bridge instance.
        run_id = bridge.state()["snapshots"]["GENERIC"]["run"]
        reopened = Studio2(bridge._workspace)
        assert not reopened.state()["snapshots"] and reopened.state()["tasks"][0]["run"] == run_id
        window.evaluate_js('selectAction("task-history"); true')
        expect_js('document.querySelector(".runbar button[data-action=task-history]")!==null')
        window.evaluate_js('document.querySelector(".runbar button[data-action=task-history]").click(); true')
        expect_js(
            '!busy && toolResults["task-history"]?.ok && '
            'document.querySelector(".result-table").textContent.includes("报告标识") && '
            'document.querySelector(".result-table").textContent.includes("历史报告独立复验")'
        )
        assert reopened.state()["tasks"][0]["operation"] == "replay"
        receipt.write_text(
            "Studio2 native bridge PASS: empty, real demo, four holdings, scope isolation, "
            "durable task history visible through native bridge, read-only after restart, "
            "unified data preview/backtest/rolling/portfolio/VPS/swap/paper/history replay, persistent input drafts, verified curve point inspection, local VPS synthetic account reconciliation, "
            + ("actual CGK train/resume/dedup and synthetic gate diagnostics zero model calls, " if with_cgk else "")
            + "6 main navigation buttons and all 15 child tools, native company and financial cognition tests, responsive DOM. Actual WebView2 content capture, visually nonblank, if requested.\n",
            encoding="utf-8",
        )
        result.append(0)
    except Exception:  # noqa: BLE001
        receipt.write_text(traceback.format_exc(), encoding="utf-8")
        result.append(1)
    finally:
        window.destroy()


def _default_workspace():
    local = os.environ.get("LOCALAPPDATA")
    if (
        getattr(sys, "frozen", False)
        and local
        and Path(sys.executable).parent.parent == Path(local) / "Programs"
        and Path(sys.executable).parent.name in {"EvoQuantPreview", "EvoQuant"}
    ):
        return Path(local) / Path(sys.executable).parent.name / "runs"
    return Path.home() / ".evoquant" / "runs"


def main(argv=None):
    parser = argparse.ArgumentParser(description="EvoQuant · EVO Desktop 量化研究工作台")
    parser.add_argument("--workspace", type=Path, default=_default_workspace())
    parser.add_argument("--native-page", choices=PAGES)
    parser.add_argument("--native-self-test", action="store_true", help="离线检查此前原版回滚运行时（只用于验收）")
    parser.add_argument("--demo", choices=MARKETS, help="显式生成已复验的人工演示")
    parser.add_argument("--export-html", type=Path, help="只读视觉核验快照；计算禁用")
    parser.add_argument("--startup-check", action="store_true", help="本地只读启动环境报告；不启动窗口或联网")
    parser.add_argument("--self-test", action="store_true", help="实际原生窗口与 JS bridge 自测")
    parser.add_argument("--with-cgk", action="store_true", help="实际 CGK 续接研究自测")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args(argv)
    if args.startup_check:
        if (
            not args.receipt
            or args.self_test
            or args.native_self_test
            or args.demo
            or args.export_html
            or args.native_page
        ):
            parser.error("--startup-check 需要 --receipt 且不能结合其他启动模式")
        from .startup_diagnostics import check, save_report

        try:
            save_report(args.receipt, check())
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        return 0
    if args.self_test and (not args.receipt or args.demo or args.export_html or args.native_page):
        parser.error("--self-test 需要 --receipt 且不能结合其他启动模式")
    if args.native_self_test:
        if args.native_page != "dashboard" or not args.receipt or args.demo or args.export_html or args.self_test:
            parser.error("--native-self-test 需要 --native-page dashboard 和 --receipt，不允许其他启动模式")
        # Same frozen executable and unmodified old Workbench; no screenshot or network dependency.
        from .desktop import main as native_main

        native_args = ["--self-test", "--offline", "--workspace", str(args.workspace), "--receipt", str(args.receipt)]
        if args.with_cgk:
            native_args.append("--with-cgk")
        return native_main(native_args)
    if args.native_page:
        try:
            return _native_window(args.workspace, args.native_page)
        except Exception as exc:  # noqa: BLE001 - explicit local startup recovery
            from .startup_diagnostics import report_failure

            return report_failure("native-window", exc)
    stage = "workspace"
    try:
        bridge = Studio2(args.workspace)
        if args.demo:
            result = bridge.demo(args.demo)
            if not result["ok"]:
                parser.error(result["error"])
        if args.export_html:
            # Exclusive new output to protect the old prototype.
            with args.export_html.open("x", encoding="utf-8") as file:
                file.write(_html(bridge.state()))
            return 0
        if not args.self_test and not args.demo:
            from .automatic_market import DesktopMarket

            bridge._market_feed = DesktopMarket(bridge._tools)
        stage = "webview-import"
        import webview

        stage = "window-create"
        window = webview.create_window(
            f"量化研究工作台 · 版本 {__version__}",
            html=_html(webview_runtime=True),
            js_api=bridge,
            width=1000 if args.self_test else 1440,
            height=650 if args.self_test else 960,
            min_size=(950, 640),
            background_color="#0b1019",
            text_select=True,
        )
        # No external URL, network service, debug console, or automatic account connection.
        bridge._window = window
        window.events.closing += lambda: not bridge._run_lock.locked()
        if "OPEN_EXTERNAL_LINKS_IN_BROWSER" in webview.settings:
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
        if "ALLOW_DOWNLOADS" in webview.settings:
            webview.settings["ALLOW_DOWNLOADS"] = False
        gui = "edgechromium" if sys.platform == "win32" else None
        stage = "webview-start"
        if args.self_test:
            result = []
            webview.start(
                _webview_smoke,
                (window, args.receipt, args.screenshot, result, bridge, args.with_cgk),
                gui=gui,
                debug=False,
            )
            return result[0] if result else 1
        worker = bridge._tools.worker
        background = threading.Thread(target=worker.run, name="shadow-research", daemon=True)
        background.start()
        try:
            webview.start(gui=gui, debug=False)
        finally:
            worker.close()
            background.join(timeout=15)
        return 0
    except Exception as exc:
        if args.self_test or args.export_html or args.demo:
            raise
        from .startup_diagnostics import report_failure

        return report_failure(stage, exc)


if __name__ == "__main__":
    raise SystemExit(main())
