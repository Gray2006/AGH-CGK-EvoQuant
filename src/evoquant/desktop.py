"""EvoQuant native desktop workbench; never connects a brokerage or exchange."""

from __future__ import annotations

import argparse
import importlib.util
import json
import queue
import threading
import time
import tkinter as tk
import webbrowser
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, ttk

from . import __version__, updates
from . import desktop_service as svc
from .dashboard import MARKETS, backtest_snapshot, portfolio_snapshot
from .desktop_layout import ACCENT, BG, BORDER, MUTED, PANEL, SELECTED, SIDEBAR, TEXT, Dashboard, Navigation, ScrollPage
from .engine import Config

COLORS = {"trend": "#64d9bd", "hold": "#e6b968", "cash": "#93a6b8", "trend_double_slippage": "#a89de7"}
NAMES = {"trend": "趋势策略", "hold": "目标仓位持有", "cash": "现金基准", "trend_double_slippage": "双倍滑点"}
FIELDS = {
    "initial_cash": "初始模拟资金",
    "fee_fixed": "固定手续费",
    "fee_bps": "费率 (bps)",
    "slippage_bps": "滑点 (bps)",
    "max_allocation": "最大仓位 (0–1)",
    "max_drawdown": "停止回撤 (0–1)",
    "max_volume_fraction": "前日成交量占比 (0–1)",
}


def pct(value) -> str:
    return f"{float(value) * 100:.2f}%"


class Workbench:
    def __init__(self, root: tk.Tk, workspace: Path, *, update_fetcher=updates.fetch_update, offline=False):
        self.root, self.workspace = root, workspace
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.events = queue.Queue()
        self.update_events = queue.Queue()
        self.update_fetcher, self.offline = update_fetcher, offline
        self.update_path = workspace / "update-settings.json"
        self.update_settings = updates.load_settings(self.update_path)
        self.auto_update = tk.BooleanVar(value=self.update_settings.automatic)
        self.update_busy = False
        self.update_result = None
        self.update_status = tk.StringVar(value="版本 " + __version__ + " · 未检查")
        self.chart_mode = tk.StringVar(value="equity")
        self.chart_hover = tk.StringVar(value="移动光标查看逐日净值/回撤")
        self.busy = False
        self.buttons = []
        self.backtest = None
        self.transfer = None
        self.csv, self.profile = tk.StringVar(), tk.StringVar()
        self.manifest = tk.StringVar()
        self.params = {key: tk.StringVar(value=value) for key, value in vars(Config()).items()}
        self.lookback = tk.StringVar(value="20")
        self.train, self.test, self.gap = (tk.StringVar(value=x) for x in ("100", "60", "1"))
        self.budget = tk.StringVar(value="2")
        self.status = tk.StringVar(value="就绪 · 所有计算在本机完成")
        root.title(f"AGH-CGK-EvoQuant  |  进化量化 · {__version__} 桌面工作台")
        icon_dir = Path(__file__).with_name("assets")
        self.brand_icon = tk.PhotoImage(master=root, file=str(icon_dir / "project-icon.png"))
        self.header_icon = tk.PhotoImage(master=root, file=str(icon_dir / "header-icon.png"))
        root.iconphoto(True, self.brand_icon)
        # Fit the initial window to actual work area; scrolling preserves
        # access on smaller displays and at system DPI scaling.
        root.geometry(f"{min(1440, root.winfo_screenwidth() - 24)}x{min(920, root.winfo_screenheight() - 90)}")
        root.minsize(850, 580)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            ".", background=BG, foreground=TEXT, fieldbackground=PANEL, bordercolor="#314657", font=("Segoe UI", 10)
        )
        style.configure("TButton", background=PANEL, padding=(9, 6), borderwidth=0, relief="flat")
        style.map("TButton", background=[("active", "#284354"), ("disabled", BG)], foreground=[("disabled", MUTED)])
        style.configure("TEntry", fieldbackground=PANEL, insertcolor=TEXT, padding=4, bordercolor=BORDER)
        style.configure("TCombobox", fieldbackground=PANEL, foreground=TEXT, background=PANEL, padding=4)
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", PANEL)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", PANEL)],
            selectforeground=[("readonly", TEXT)],
        )
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Sidebar.TFrame", background=SIDEBAR)
        style.configure("Brand.TLabel", background=SIDEBAR, foreground=TEXT, font=("Segoe UI", 15, "bold"))
        style.configure("NavGroup.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Nav.TButton", background=BG, foreground=MUTED, anchor="w", padding=(9, 4))
        style.configure("NavSelected.TButton", background=SELECTED, foreground=ACCENT, anchor="w", padding=(9, 4))
        style.map("NavSelected.TButton", background=[("active", SELECTED)], foreground=[("active", ACCENT)])
        style.configure("Primary.TButton", background=ACCENT, foreground="#101923", font=("Segoe UI", 10, "bold"))
        style.map("Primary.TButton", background=[("active", "#8cebd6")], foreground=[("active", "#101923")])
        style.configure("Mini.TButton", padding=(5, 3), font=("Segoe UI", 9))
        style.configure(
            "Risk.Horizontal.TProgressbar",
            background=ACCENT,
            troughcolor=BORDER,
            borderwidth=0,
            thickness=9,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
        )
        style.configure(
            "Breach.Horizontal.TProgressbar",
            background="#f2798b",
            troughcolor=BORDER,
            borderwidth=0,
            thickness=9,
            lightcolor="#f2798b",
            darkcolor="#f2798b",
        )
        style.configure("Head.TLabel", foreground=TEXT, font=("Segoe UI", 17, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Accent.TLabel", foreground=ACCENT, font=("Segoe UI", 11, "bold"))
        style.configure(
            "Treeview", fieldbackground=PANEL, background=PANEL, foreground=TEXT, rowheight=23, borderwidth=0
        )
        style.configure(
            "Treeview.Heading",
            background="#1c2a3c",
            foreground=MUTED,
            padding=4,
            lightcolor="#1c2a3c",
            darkcolor="#1c2a3c",
            bordercolor=BORDER,
            relief="flat",
        )
        style.configure("Treeview", lightcolor=PANEL, darkcolor=PANEL, bordercolor=BORDER, relief="flat")
        style.configure("TSeparator", background=BORDER)
        style.map("Treeview", background=[("selected", "#385667")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(10, 5), background=PANEL)
        style.map("TNotebook.Tab", background=[("selected", SELECTED)], foreground=[("selected", ACCENT)])
        for axis in ("Vertical", "Horizontal"):
            style.configure(
                axis + ".TScrollbar",
                background="#36465a",
                troughcolor=BG,
                bordercolor=BG,
                lightcolor="#36465a",
                darkcolor="#36465a",
                arrowcolor=MUTED,
                arrowsize=10,
            )
        shell = ttk.Frame(root)
        shell.pack(fill="both", expand=True)
        sidebar = ttk.Frame(shell, style="Sidebar.TFrame", width=186)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        brand = ttk.Frame(sidebar, style="Sidebar.TFrame", padding=(12, 14))
        brand.pack(fill="x")
        ttk.Label(brand, image=self.header_icon, style="Brand.TLabel").pack(side="left", padx=(0, 5))
        ttk.Label(brand, text="EvoQuant", style="Brand.TLabel").pack(side="left")
        end = ttk.Frame(sidebar, style="Sidebar.TFrame", padding=(10, 7))
        end.pack(side="bottom", fill="x")
        ttk.Button(end, text="检查更新", command=self.manual_update, style="Nav.TButton").pack(fill="x")
        ttk.Label(end, textvariable=self.update_status, wraplength=155, style="Muted.TLabel").pack(anchor="w", pady=4)
        ttk.Label(end, text="●  本地模拟 · 无实盘通道", style="Muted.TLabel").pack(anchor="w")
        sidebar_scroll = ScrollPage(sidebar, padding=0)
        sidebar_scroll.pack(fill="both", expand=True)
        sidebar_scroll.horizontal_enabled = False
        sidebar_scroll.horizontal.grid_remove()
        body = ttk.Frame(shell)
        body.pack(side="right", fill="both", expand=True)
        header = ttk.Frame(body, padding=(15, 11))
        header.pack(fill="x")
        self.page_heading = tk.StringVar(value="工作台")
        ttk.Label(header, textvariable=self.page_heading, style="Head.TLabel").pack(side="left")
        ttk.Label(header, text="  模拟研究", style="Accent.TLabel").pack(side="left", padx=8)
        self.market_var = tk.StringVar(value=MARKETS["GENERIC"])
        market_picker = ttk.Combobox(
            header, textvariable=self.market_var, values=tuple(MARKETS.values()), width=10, state="readonly"
        )
        market_picker.pack(side="right")
        market_picker.bind("<<ComboboxSelected>>", self.dashboard_market_changed)
        ttk.Label(header, text="报告市场", style="Muted.TLabel").pack(side="right", padx=6)
        ttk.Separator(body).pack(fill="x", padx=12)
        self.tabs = Navigation(body, sidebar_scroll.content, self.page_heading, root)
        self.tabs.pack(fill="both", expand=True)
        self.tabs.group("概览")
        self.dashboard_tab = self.page("工作台", "工作台", dashboard=True)
        self.data_tab = self.page("01  行情与规则", "行情与规则")
        self.live_tab = self.page("09  实时行情", "实时行情")
        self.paper_tab = self.page("07  模拟账户", "模拟账户")
        self.history_paper_tab = self.page("08  历史模拟", "历史模拟")
        self.tabs.group("研究")
        self.sim_tab = self.page("02  回测工作台", "策略回测")
        self.strategy_tab = self.page("10  策略工坊", "策略工坊")
        self.portfolio_tab = self.page("11  组合研究", "组合研究")
        self.rolling_tab = self.page("03  样本外验证", "样本外验证")
        self.transfer_tab = self.page("04  跨市场迁移", "跨市场迁移")
        self.cgk_tab = self.page("05  CGK 学习", "CGK 进化")
        self.swap_tab = self.page("12  合约研究", "合约研究")
        self.tabs.group("治理")
        self.vps_tab = self.page("13  VPS 复盘", "VPS 复盘")
        self.batch_tab = self.page("VPS 批量研究", "VPS 批量研究")
        self.history_tab = self.page("06  历史与审计", "历史与审计")
        self.help_tab = self.page("系统设置与帮助", "系统设置与帮助")
        self.dashboard = Dashboard(
            self.dashboard_tab,
            lambda market: self.market_var.set(MARKETS[market]),
            lambda: self.tabs.select(self.sim_tab),
            self.dashboard_demo,
            lambda: self.tabs.select(self.history_tab),
            lambda: self.tabs.select(self.cgk_tab),
            lambda: self.tabs.select(self.paper_tab),
            lambda: self.tabs.select(self.portfolio_tab),
        )
        self.make_data()
        self.make_sim()
        self.make_rolling()
        self.make_transfer()
        self.make_cgk()
        self.make_history()
        self.make_paper()
        self.make_history_paper()
        self.make_live()
        self.make_strategy()
        self.make_portfolio()
        self.make_swap()
        self.make_vps()
        self.make_batch()
        self.make_help()
        cached = self.update_settings.prior_notice(__version__)
        if cached and cached.state == "available" and not self.offline:
            self.update_result = cached
            self.update_status.set(f"上次发现 {cached.latest} · 待复查")
            self.release_button.configure(state="normal")
        self.tabs.select(self.dashboard_tab)
        footer = ttk.Frame(body, padding=(15, 6))
        footer.pack(side="bottom", fill="x", before=self.tabs)
        ttk.Label(footer, textvariable=self.status, wraplength=680).pack(side="left", fill="x")
        root.after(50, self.poll)
        root.after(80, self.poll_updates)
        root.after(5000, self.live_tick)
        if not offline:
            root.after(500, self.check_automatic_update)

    def page(self, name, label, *, dashboard=False):
        return self.tabs.add_page(name, label, dashboard=dashboard)

    def dashboard_demo(self):
        # Explicit demo does not modify user input fields or the existing account.
        self.start("人工演示回测", lambda: svc.backtest(self.workspace, None, None, Config(), 20), self.show_backtest)

    def dashboard_market_changed(self, _event=None):
        market = next(k for k, v in MARKETS.items() if v == self.market_var.get())
        self.dashboard.set_market(market)
        self.tabs.select(self.dashboard_tab)

    def button(self, parent, label, action, **pack):
        widget = ttk.Button(parent, text=label, command=action)
        widget.pack(**pack)
        self.buttons.append(widget)
        return widget

    def title(self, parent, title, detail):
        ttk.Label(parent, text=title, style="Head.TLabel").pack(anchor="w")
        ttk.Label(parent, text=detail, style="Muted.TLabel", wraplength=710).pack(anchor="w", pady=(5, 12))

    def chooser(self, parent, label, var, extension):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text=label, width=19).pack(side="left")
        entry = ttk.Entry(row, textvariable=var)
        entry.pack(side="left", fill="x", expand=True, padx=8)

        def choose():
            path = filedialog.askopenfilename(parent=self.root, filetypes=[(extension.upper(), "*" + extension)])
            if path:
                var.set(path)

        self.button(row, "浏览…", choose, side="left")
        self.button(row, "清空", lambda: var.set(""), side="left", padx=(5, 0))

    def table(self, parent, columns, height=10):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=5)
        tree = ttk.Treeview(frame, columns=list(columns), show="headings", height=height)
        for column, title in columns.items():
            tree.heading(column, text=title)
            tree.column(column, width=110, minwidth=70, anchor="center")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    @staticmethod
    def fill(tree, rows):
        tree.delete(*tree.get_children())
        for row in rows:
            tree.insert("", "end", values=row)

    def source(self):
        csv = Path(self.csv.get()).expanduser() if self.csv.get().strip() else None
        profile = Path(self.profile.get()).expanduser() if self.profile.get().strip() else None
        if profile and not csv:
            raise ValueError("请先选择与规则匹配的 CSV")
        return csv, profile

    def make_data(self):
        p = self.data_tab
        self.title(
            p, "本地行情 & 市场规则", "离线 CSV；不联网抓行情。留空即人工演示；市场模式需要匹配的 CSV 与规则 JSON。"
        )
        self.chooser(p, "行情 CSV", self.csv, ".csv")
        self.chooser(p, "市场规则 JSON", self.profile, ".json")
        self.data_info = tk.StringVar(value="尚未校验数据")
        bar = ttk.Frame(p)
        bar.pack(fill="x")
        self.button(bar, "校验并预览", self.preview, side="left", pady=10)
        self.button(bar, "人工行情", self.demo_source, side="left", padx=8)
        ttk.Label(p, textvariable=self.data_info, wraplength=950).pack(anchor="w", pady=5)
        self.data_table = self.table(
            p, {"date": "日期", "open": "开盘", "close": "收盘", "volume": "成交量", "tradable": "可交易"}, 15
        )

    def demo_source(self):
        self.csv.set("")
        self.profile.set("")
        self.preview()

    def preview(self):
        try:
            csv, profile = self.source()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("数据校验", lambda: svc.preview(csv, profile), self.show_preview)

    def show_preview(self, result):
        self.data_info.set(
            f"{result['market']}  |  {result['count']} 条  |  {result['first']} → {result['last']}\n"
            f"SHA-256  {result['sha256']}  · 最近 200 条"
        )
        self.fill(self.data_table, result["rows"])

    def make_sim(self):
        p = self.sim_tab
        self.title(
            p, "策略回测", "趋势 / 持有 / 现金 / 成本压力比较。自定义市场模式使用规则声明的手续费，仅展示趋势策略。"
        )
        pane = ttk.Panedwindow(p, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane, padding=(0, 0, 12, 0))
        right = ttk.Frame(pane, padding=(8, 0, 0, 0))
        pane.add(left, weight=1)
        pane.add(right, weight=5)
        ttk.Label(left, text="模拟参数", style="Accent.TLabel").pack(anchor="w")
        for key, title in FIELDS.items():
            self.field(left, title, self.params[key])
        self.field(left, "趋势窗口", self.lookback)
        ttk.Label(left, text="行情来源在 01 页选择；留空使用人工数据。", style="Muted.TLabel", wraplength=230).pack(
            anchor="w", pady=6
        )
        self.button(left, "运行并独立复验", self.run_backtest, fill="x", pady=(12, 4))
        self.button(left, "打开已复验 HTML", self.open_html, fill="x", pady=4)
        self.button(left, "导出模拟成交 CSV", self.export_fills, fill="x", pady=4)
        self.metrics = tk.StringVar(value="尚未运行，请选择人工演示或本地行情。")
        ttk.Label(right, textvariable=self.metrics, style="Accent.TLabel", wraplength=780).pack(anchor="w", pady=5)
        tools = ttk.Frame(right)
        tools.pack(fill="x")
        ttk.Radiobutton(tools, text="净值", variable=self.chart_mode, value="equity", command=self.draw_chart).pack(
            side="left"
        )
        ttk.Radiobutton(tools, text="回撤", variable=self.chart_mode, value="drawdown", command=self.draw_chart).pack(
            side="left", padx=8
        )
        ttk.Label(tools, textvariable=self.chart_hover, style="Muted.TLabel").pack(side="left", padx=10)
        self.canvas = tk.Canvas(right, bg=PANEL, height=285, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=5)
        self.canvas.bind("<Configure>", lambda _: self.draw_chart())
        self.canvas.bind("<Motion>", self.hover_chart)
        self.canvas.bind("<Leave>", self.leave_chart)
        lower = ttk.Notebook(right)
        lower.pack(fill="both", expand=True)
        results = ttk.Frame(lower)
        fills = ttk.Frame(lower)
        orders = ttk.Frame(lower)
        lower.add(results, text="策略对比")
        lower.add(fills, text="模拟成交")
        lower.add(orders, text="风控与委托")
        self.metrics_table = self.table(
            results,
            {"name": "策略", "return": "收益", "dd": "最大回撤", "fee": "手续费", "fills": "成交", "stop": "风控停止"},
            5,
        )
        self.fills_table = self.table(
            fills, {"day": "日期", "side": "方向", "qty": "数量", "price": "价格", "fee": "手续费"}, 5
        )
        self.orders_table = self.table(
            orders, {"day": "日期", "side": "方向", "qty": "请求量", "fill": "成交量", "reason": "原因"}, 5
        )

    def field(self, parent, title, variable):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=title).pack(anchor="w")
        ttk.Entry(row, textvariable=variable, width=14).pack(fill="x")

    def run_backtest(self):
        try:
            csv, profile = self.source()
            config = Config(**{key: var.get() for key, var in self.params.items()})
            lookback = int(self.lookback.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "回测及复验", lambda: svc.backtest(self.workspace, csv, profile, config, lookback), self.show_backtest
        )

    def show_backtest(self, output):
        self.backtest = output
        self.dashboard.accept(backtest_snapshot(output))
        results = output["results"]
        trend = results["trend"]
        m = trend["metrics"]
        end = trend["curve"][-1]
        position = end.get("position_quantity", end.get("shares"))
        self.metrics.set(
            f"{output['source']} · 离线复验通过  |  净值 {m['end_equity']}  |  "
            f"收益 {pct(m['net_return'])}  |  回撤 {pct(m['max_drawdown'])}\n"
            f"模拟现金 {end['cash']} · 持仓 {position} · 手续费 {m['fees']}"
        )
        self.fill(
            self.metrics_table,
            [
                (
                    NAMES[k],
                    pct(v["metrics"]["net_return"]),
                    pct(v["metrics"]["max_drawdown"]),
                    v["metrics"]["fees"],
                    v["metrics"]["fills"],
                    "是" if v["metrics"]["risk_stopped"] else "否",
                )
                for k, v in results.items()
            ],
        )
        side = lambda row: "买入" if row["side"] == "buy" else "卖出"
        self.fill(
            self.fills_table,
            [
                (r["date"], side(r), r.get("asset_quantity", r.get("shares")), r["price"], r["fee"])
                for r in trend["fills"]
            ],
        )
        self.fill(
            self.orders_table,
            [
                (
                    r["date"],
                    side(r),
                    r.get("requested_quantity", r.get("requested")),
                    r.get("filled_quantity", r.get("filled")),
                    r["reason"],
                )
                for r in trend["orders"]
            ],
        )
        self.draw_chart()
        self.refresh_history()

    def draw_chart(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if not self.backtest or w < 100 or h < 100:
            c.create_text(w / 2, h / 2, text="净值曲线将在复验完成后显示", fill=MUTED)
            return
        mode = self.chart_mode.get()
        series = {key: [float(r[mode]) for r in x["curve"]] for key, x in self.backtest["results"].items()}
        low, high = min(min(v) for v in series.values()), max(max(v) for v in series.values())
        extent = high - low or max(abs(high) * 0.01, 1)
        low -= extent * 0.05
        high += extent * 0.05
        left, top, right, bottom = 78, 42, w - 20, h - 33
        for i in range(5):
            y = top + (bottom - top) * i / 4
            c.create_line(left, y, right, y, fill="#314657")
            yvalue = high - (high - low) * i / 4
            c.create_text(
                left - 8, y, text=pct(yvalue) if mode == "drawdown" else f"{yvalue:,.0f}", fill=MUTED, anchor="e"
            )
        for i, (key, vals) in enumerate(series.items()):
            stride = max(1, len(vals) // 1500)
            indexes = sorted(set(range(0, len(vals), stride)) | {len(vals) - 1})
            points = [
                coord
                for j in indexes
                for coord in (
                    left + (right - left) * j / max(1, len(vals) - 1),
                    top + (bottom - top) * (high - vals[j]) / (high - low),
                )
            ]
            c.create_line(*points, fill=COLORS[key], width=2)
            c.create_text(left + i * min(142, (right - left) / 4), 18, text=NAMES[key], fill=COLORS[key], anchor="w")
        curve = self.backtest["results"]["trend"]["curve"]
        c.create_text(left, bottom + 16, text=curve[0]["date"], fill=MUTED, anchor="w")
        c.create_text(right, bottom + 16, text=curve[-1]["date"], fill=MUTED, anchor="e")

    def hover_chart(self, event):
        if not self.backtest:
            return
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        left, right = 78, w - 20
        if not left <= event.x <= right or not 42 <= event.y <= h - 33 or right <= left:
            self.leave_chart()
            return
        curve = self.backtest["results"]["trend"]["curve"]
        index = min(len(curve) - 1, max(0, round((event.x - left) / (right - left) * (len(curve) - 1))))
        row = curve[index]
        self.chart_hover.set(f"{row['date']} · 净值 {row['equity']} · 回撤 {pct(row['drawdown'])}")
        c.delete("crosshair")
        x = left + (right - left) * index / max(1, len(curve) - 1)
        c.create_line(x, 42, x, h - 33, fill=MUTED, dash=(3, 3), tags="crosshair")

    def leave_chart(self, _event=None):
        self.canvas.delete("crosshair")
        self.chart_hover.set("移动光标查看逐日净值/回撤")

    def export_fills(self):
        if not self.backtest:
            self.status.set("先运行或重放回测")
            return
        dest = filedialog.asksaveasfilename(
            parent=self.root, title="导出模拟成交（新文件）", defaultextension=".csv", filetypes=[("CSV", "*.csv")]
        )
        if not dest:
            return
        run = self.backtest["path"]
        self.start(
            "复验并导出成交",
            lambda: svc.export_fills(run, Path(dest)),
            lambda count: self.status.set(f"导出完成 · {count} 条模拟成交"),
        )

    def open_html(self):
        if not self.backtest or not (self.backtest["path"] / "report.html").is_file():
            self.status.set("当前记录没有 HTML；市场模式使用本地 JSON。")
            return
        path = self.backtest["path"]
        self.start(
            "重验报告", lambda: svc.reopen(path), lambda _: webbrowser.open((path / "report.html").resolve().as_uri())
        )

    def make_rolling(self):
        p = self.rolling_tab
        self.title(p, "滚动样本外验证", "每折训练与测试隔离；双倍成本压力，不将历史收益视为上线批准。")
        row = ttk.Frame(p)
        row.pack(fill="x")
        for name, var in (("最少训练日", self.train), ("独立测试日", self.test), ("隔离日", self.gap)):
            group = ttk.Frame(row)
            group.pack(side="left", padx=(0, 12))
            self.field(group, name, var)
        self.button(row, "计算并复验", self.run_rolling, side="left", pady=14)
        self.rolling_info = tk.StringVar(value="尚未运行")
        ttk.Label(p, textvariable=self.rolling_info, wraplength=950).pack(anchor="w", pady=10)
        self.rolling_table = self.table(
            p,
            {
                "regime": "情景",
                "days": "日收益样本",
                "positive": "正超额折",
                "risk": "风控停止折",
                "excess": "平均日超额",
            },
            12,
        )

    def run_rolling(self):
        try:
            csv, profile = self.source()
            train, test, gap = (int(x.get()) for x in (self.train, self.test, self.gap))
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("滚动验证", lambda: svc.rolling(self.workspace, csv, profile, train, test, gap), self.show_rolling)

    def show_rolling(self, result):
        self.refresh_history()
        report = result["report"]
        self.rolling_info.set(
            f"复验通过 · {len(report['folds'])} 折 · {report['test_backtests']} 次测试回测\n{result['path']}"
        )
        self.fill(
            self.rolling_table,
            [
                (
                    k,
                    v["periods"],
                    v["positive_folds"],
                    v["candidate_risk_stops"],
                    "不可用" if v["mean_paired_excess"] is None else pct(v["mean_paired_excess"]),
                )
                for k, v in report["summary"].items()
            ],
        )

    def make_transfer(self):
        p = self.transfer_tab
        self.title(p, "留一市场迁移研究", "四个市场；目标市场不参与选参。空清单使用四条不同人工行情。")
        self.chooser(p, "研究清单 JSON", self.manifest, ".json")
        row = ttk.Frame(p)
        row.pack(fill="x")
        self.button(row, "运行四市场验证", self.run_transfer, side="left", pady=10)
        self.button(row, "仅训练证据 → CGK", self.import_transfer, side="left", padx=8)
        self.transfer_info = tk.StringVar(value="尚未运行")
        ttk.Label(p, textvariable=self.transfer_info, wraplength=950).pack(anchor="w", pady=8)
        self.transfer_table = self.table(
            p,
            {
                "target": "目标市场",
                "peers": "参与训练",
                "selected": "迁移窗口",
                "local": "本地对照窗口",
                "gate": "验证闸门",
            },
            10,
        )

    def run_transfer(self):
        manifest = Path(self.manifest.get()).expanduser() if self.manifest.get().strip() else None
        self.start("四市场验证", lambda: svc.transfer(self.workspace, manifest), self.show_transfer)

    def show_transfer(self, result):
        self.refresh_history()
        self.transfer = result
        report = result["report"]
        self.transfer_info.set(
            f"复验通过 · {report['source_kind']} · {report['training_backtests']} 次训练 / "
            f"{report['test_backtests']} 次测试 · 非统计批准\n{result['path']}"
        )
        gates = {"passed_mechanism_gate": "机制通过", "rejected_on_heldout": "独立测试拒绝", "abstained": "不选候选"}
        self.fill(
            self.transfer_table,
            [
                (
                    f["held_out_market"],
                    ", ".join(f["peer_training_markets"]),
                    f["peer_selected_lookback"],
                    f["local_selected_lookback"],
                    gates.get(f["transfer_gate"], f["transfer_gate"]),
                )
                for f in report["folds"]
            ],
        )

    def import_transfer(self):
        if not self.transfer:
            self.status.set("先运行并复验跨市场研究")
            return
        transfer = self.transfer
        self.start(
            "CGK 训练证据导入",
            lambda: svc.learn_transfer(self.workspace, transfer["manifest"], transfer["path"] / "report.json"),
            self.show_learning,
        )

    def make_cgk(self):
        p = self.cgk_tab
        available = importlib.util.find_spec("agh_cgk") is not None
        self.title(p, "CGK 自主研究", "可选 CGK 1.2.0 / 1.3.0 / 1.4.0 运行时 · 本地证据记忆与有限预算试验 · 不调用模型或交易接口")
        ttk.Label(
            p,
            text="CGK 已检测到" if available else "未安装 CGK：核心功能不受影响；源码环境可安装 .[cgk]",
            style="Accent.TLabel",
        ).pack(anchor="w", pady=10)
        row = ttk.Frame(p)
        row.pack(fill="x")
        self.field(row, "本次训练预算（0–4）", self.budget)
        self.button(row, "开始 / 续接学习", self.run_learning, pady=8, anchor="w")
        self.learning_info = tk.StringVar(value="尚未运行。相同数据摘要使用相同 SQLite 实验。")
        ttk.Label(p, textvariable=self.learning_info, wraplength=950).pack(anchor="w", pady=8)
        self.learning_table = self.table(p, {"field": "证据项", "value": "值"}, 12)

    def run_learning(self):
        try:
            csv, profile = self.source()
            if profile:
                raise ValueError("声明式市场请使用跨市场证据导入；此学习入口仅支持通用日线。")
            budget = int(self.budget.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("CGK 本地研究", lambda: svc.learn(self.workspace, csv, budget), self.show_learning)

    def show_learning(self, result):
        report = result["report"]
        self.tabs.select(self.cgk_tab)
        self.learning_info.set(f"本地实验已记录 · {result['path']}\n未连接实盘；模型调用 0")
        self.fill(
            self.learning_table,
            [(k, str(v)) for k, v in report.items() if isinstance(v, (str, int, bool)) or v is None],
        )

    def make_history(self):
        p = self.history_tab
        self.title(p, "历史记录及复验", "回测、滚动研究和跨市场研究独立保存；重新打开时重新计算并拒绝篡改。")
        row = ttk.Frame(p)
        row.pack(fill="x")
        self.button(row, "刷新", self.refresh_history, side="left")
        self.button(row, "复验并打开选中记录", self.open_history, side="left", padx=8)
        self.history_table = self.table(p, {"run": "本地运行目录", "kind": "类型"}, 16)
        self.history_table.column("run", width=560, anchor="w")
        self.refresh_history()

    def refresh_history(self):
        rows = []
        for pattern, kind in (
            ("backtest-*", "策略回测"),
            ("rolling-*", "滚动研究"),
            ("transfer-*", "跨市场"),
            ("strategy-*", "表达式研究"),
            ("external-*", "外部统计验证"),
            ("explore-*", "CGK 主动探索"),
            ("sealed-review-*", "冻结候选外部验证"),
            ("portfolio-*", "组合研究"),
            ("swap-research-*", "合约研究"),
            ("swap-window-*", "合约多时段留出"),
            ("vps-spot-*", "VPS 多时段参考"),
            ("vps-audit-*", "VPS 成交归因"),
            ("mining-*", "策略结构挖掘"),
            ("composed-*", "冻结组合闭环"),
            ("committed-external-*", "外部预登记承诺"),
        ):
            rows.extend(
                (p.name, kind)
                for p in self.workspace.glob(pattern)
                if p.is_dir()
                and not p.is_symlink()
                and (
                    not pattern.startswith(
                        (
                            "strategy-",
                            "external-",
                            "sealed-review-",
                            "portfolio-",
                            "mining-",
                            "swap-research-",
                            "swap-window-",
                            "vps-spot-",
                            "vps-audit-",
                        )
                    )
                    or (p / "report.json").is_file()
                )
                and (not pattern.startswith("explore-") or (p / "training.sqlite").is_file())
                and (
                    not pattern.startswith(("composed-", "committed-external-")) or (p / "commitment.sqlite").is_file()
                )
            )
        self.fill(self.history_table, sorted(rows))

    def open_history(self):
        selection = self.history_table.selection()
        if not selection:
            self.status.set("请选择一条记录")
            return
        name = self.history_table.item(selection[0], "values")[0]
        path = self.workspace / name
        if name.startswith("rolling-"):
            self.start("滚动研究重放", lambda: svc.reopen_rolling(path), self.history_rolling)
        elif name.startswith("committed-external-"):
            self.start(
                "外部预登记与首次结果复验", lambda: svc.reopen_committed_external(path), self.show_external_commitment
            )
        elif name.startswith("composed-"):
            self.start("冻结组合复验", lambda: svc.reopen_composed_portfolio(path), self.show_composed)
        elif name.startswith("vps-spot-"):
            self.start("VPS 参考复验", lambda: svc.reopen_vps_spot(path), self.show_vps)
        elif name.startswith("vps-audit-"):
            self.start("VPS 成交归因复验", lambda: svc.reopen_vps_audit(path), self.show_vps)
        elif name.startswith("swap-window-"):
            self.start("合约多时段复验", lambda: svc.reopen_swap_window(path), self.show_swap)
        elif name.startswith("swap-research-"):
            self.start("合约研究复验", lambda: svc.reopen_swap(path), self.show_swap)
        elif name.startswith("portfolio-"):
            self.start("组合研究复验", lambda: svc.reopen_portfolio(path), self.show_portfolio)
        elif name.startswith("mining-"):
            self.start("策略结构挖掘复验", lambda: svc.reopen_mining(path), self.show_mining)
        elif name.startswith("sealed-review-"):
            self.start("封存候选复验", lambda: svc.reopen_exploration_review(path), self.show_exploration_review)
        elif name.startswith("explore-"):
            self.start("CGK探索回执复验", lambda: svc.reopen_exploration(path), self.show_exploration)
        elif name.startswith("external-"):
            self.start("外部统计验证重放", lambda: svc.reopen_external(path), self.show_external)
        elif name.startswith("strategy-"):
            self.start("表达式研究重放", lambda: svc.reopen_strategy(path), self.show_strategy)
        elif name.startswith("transfer-"):
            self.start("跨市场研究重放", lambda: svc.reopen_transfer(path), self.history_transfer)
        else:
            self.start("历史重放", lambda: svc.reopen(path), self.history_result)

    def history_rolling(self, result):
        self.tabs.select(self.rolling_tab)
        self.show_rolling(result)

    def history_transfer(self, result):
        self.tabs.select(self.transfer_tab)
        self.show_transfer(result)

    def history_result(self, result):
        self.tabs.select(self.sim_tab)
        self.show_backtest(result)

    def make_paper(self):
        p = self.paper_tab
        self.title(p, "持久模拟账户", "独立 SQLite 账本 · 只接受本地模拟事件，不连接行情、券商或资金账户。")
        self.paper_db = tk.StringVar(value=str(self.workspace / "paper.sqlite"))
        self.paper_events = tk.StringVar()
        self.paper_kind = tk.StringVar(value="paper")
        self.paper_currency = tk.StringVar(value="CNY")
        self.paper_cash = tk.StringVar(value="1000000")
        self.paper_info = tk.StringVar(value="新建模拟账户，或选择现有数据库进行回放核验。")
        self.paper_result = None
        self.chooser(p, "账户数据库", self.paper_db, ".sqlite")
        self.chooser(p, "模拟事件 JSONL", self.paper_events, ".jsonl")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="账本模式").pack(side="left")
        ttk.Combobox(row, textvariable=self.paper_kind, values=("paper", "a_share"), state="readonly", width=10).pack(
            side="left", padx=8
        )
        ttk.Label(row, text="币种").pack(side="left")
        ttk.Entry(row, textvariable=self.paper_currency, width=8).pack(side="left", padx=8)
        ttk.Label(row, text="初始现金（最小货币单位）").pack(side="left")
        ttk.Entry(row, textvariable=self.paper_cash, width=14).pack(side="left", padx=8)
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        self.button(row, "新建账户", self.paper_create, side="left")
        self.button(row, "原子导入事件", self.paper_apply, side="left", padx=8)
        self.button(row, "回放并核验", self.paper_refresh, side="left")
        ttk.Label(p, textvariable=self.paper_info, wraplength=950).pack(anchor="w", pady=8)
        self.paper_table = self.table(p, {"field": "账本项目", "value": "值"}, 12)
        self.paper_table.column("field", width=230, anchor="w")
        self.paper_table.column("value", width=560, anchor="w")

    def paper_path(self):
        value = self.paper_db.get().strip()
        if not value:
            raise ValueError("请选择账户数据库路径")
        return Path(value).expanduser()

    def paper_create(self):
        try:
            path = self.paper_path()
            cash = int(self.paper_cash.get())
            currency, kind = self.paper_currency.get().strip(), self.paper_kind.get()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "创建模拟账户",
            lambda: svc.invoke("paper-init", "--db", path, "--currency", currency, "--cash", cash, "--kind", kind),
            self.show_paper,
        )

    def paper_apply(self):
        try:
            path = self.paper_path()
            if not self.paper_events.get().strip():
                raise ValueError("请选择本地模拟事件 JSONL")
            events = Path(self.paper_events.get()).expanduser()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "原子导入模拟事件", lambda: svc.invoke("paper-apply", "--db", path, "--events", events), self.show_paper
        )

    def paper_refresh(self):
        try:
            path = self.paper_path()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("模拟账户回放核验", lambda: svc.invoke("paper-status", "--db", path), self.show_paper)

    def show_paper(self, result):
        self.paper_result = result
        report = result.get("account", result)
        state = report["state"]
        receipts = result.get("receipts", [])
        retries = sum(r["replayed"] for r in receipts)
        self.paper_info.set(
            f"回放核验通过 · {report['event_count']} 个唯一事件"
            f" · 本轮新增 {len(receipts) - retries} / 重试 {retries}"
            f"\n{report['kind']} · {state['currency']} · 账本摘要 {report['head_sha256'][:16]}"
        )
        rows = [
            ("交易会话", state["session"]),
            ("已结算现金", state["settled_cash"]),
            ("可用现金", state["available_cash"]),
            ("冻结现金", state["frozen_cash"]),
            ("未结算资金", state["unsettled_cash"]),
            ("有效委托数", len(state["open_orders"])),
        ]
        rows.extend(("持仓 / " + k, v) for k, v in state["positions"].items())
        rows.extend(("委托 / " + k, json.dumps(v, ensure_ascii=False)) for k, v in state["open_orders"].items())
        self.fill(self.paper_table, rows)
        self.tabs.select(self.paper_tab)

    def make_history_paper(self):
        p = self.history_paper_tab
        self.title(p, "历史行情 → 模拟账本", "按冻结会话续跑；真实声明数据须提供单独日历。仿真成交，不连接实盘。")
        self.hp_folder = tk.StringVar()
        self.hp_calendar = tk.StringVar()
        self.hp_db = tk.StringVar(value=str(self.workspace / "history-paper.sqlite"))
        self.hp_kind = tk.StringVar(value="trend")
        self.hp_lookback = tk.StringVar(value="20")
        self.hp_cash = tk.StringVar(value="10000")
        self.hp_sessions = tk.StringVar(value="64")
        self.hp_info = tk.StringVar(value="选择已核验的历史缓存目录、日历和新模拟账本。")
        self.hp_result = None
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="历史快照目录", width=19).pack(side="left")
        ttk.Entry(row, textvariable=self.hp_folder).pack(side="left", fill="x", expand=True, padx=8)

        def choose_folder():
            path = filedialog.askdirectory(parent=self.root)
            if path:
                self.hp_folder.set(path)

        self.button(row, "浏览…", choose_folder, side="left")
        self.chooser(p, "交易日历 CSV", self.hp_calendar, ".csv")
        self.chooser(p, "绑定账本", self.hp_db, ".sqlite")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        ttk.Label(row, text="策略").pack(side="left")
        ttk.Combobox(row, textvariable=self.hp_kind, values=("trend", "hold", "cash"), state="readonly", width=9).pack(
            side="left", padx=8
        )
        for label, variable, width in (
            ("周期", self.hp_lookback, 8),
            ("初始金额", self.hp_cash, 12),
            ("每次会话数", self.hp_sessions, 8),
        ):
            ttk.Label(row, text=label).pack(side="left")
            ttk.Entry(row, textvariable=variable, width=width).pack(side="left", padx=8)
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        self.button(row, "创建并启动", lambda: self.run_history_paper(create=True), side="left")
        self.button(row, "继续模拟", self.run_history_paper, side="left", padx=8)
        self.button(row, "只读复验", lambda: self.run_history_paper(verify=True), side="left")
        ttk.Label(p, textvariable=self.hp_info, wraplength=950).pack(anchor="w", pady=8)
        self.hp_table = self.table(p, {"field": "检查项", "value": "值"}, 10)
        self.hp_table.column("field", width=230, anchor="w")
        self.hp_table.column("value", width=560, anchor="w")

    def run_history_paper(self, *, create=False, verify=False):
        try:
            if not self.hp_folder.get().strip() or not self.hp_db.get().strip():
                raise ValueError("请选择历史快照和绑定账本")
            folder, db = (Path(v.get()).expanduser() for v in (self.hp_folder, self.hp_db))
            args = [
                "paper-history",
                "--folder",
                folder,
                "--db",
                db,
                "--strategy",
                self.hp_kind.get(),
                "--lookback",
                int(self.hp_lookback.get()),
                "--initial-cash",
                self.hp_cash.get(),
                "--max-sessions",
                0 if verify else int(self.hp_sessions.get()),
            ]
            if self.hp_calendar.get().strip():
                args.extend(["--calendar", Path(self.hp_calendar.get()).expanduser()])
            if create:
                args.append("--create")
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("历史行情模拟及对账", lambda: svc.invoke(*args), self.show_history_paper)

    def show_history_paper(self, result):
        self.hp_result = result
        self.tabs.select(self.history_paper_tab)
        self.hp_info.set(
            f"完成 {result['completed_sessions']} / {result['total_sessions']} 个会话"
            f" · 本轮新增 {result['new_sessions']} · 复验 {result['reconciled_sessions']}"
            f"\n绑定摘要 {result['binding'][:16]} · 模型调用 0"
        )
        state = result["ledger"]["state"]
        last = result["last_session"] or {}
        rows = [
            ("行情日期", last.get("date", "未开始")),
            ("上一信号可用时间", last.get("signal_available_at")),
            ("模拟委托 / 成交", f"{result['orders']} / {result['fills']}"),
            ("可用现金（最小货币单位）", state["available_cash"]),
            ("未结算资金（最小货币单位）", state["unsettled_cash"]),
            ("净值（最小货币单位）", last.get("equity_minor")),
            ("数据来源", result["identity"]["history"]["source"]),
            ("日历摘要", result["identity"]["calendar_sha256"] or "合成样本 / 无独立日历"),
            ("运行性质", "历史模拟 · 无实盘通道"),
        ]
        rows.extend(("持仓 / " + k, v) for k, v in state["positions"].items())
        self.fill(self.hp_table, rows)

    def make_live(self):
        p = self.live_tab
        self.title(
            p, "实时行情与数据健康", "只读公开现货快照 / 授权本地报价。显示源时点、实际往返延迟和缓存状态；不自动交易。"
        )
        self.live_db = tk.StringVar(value=str(self.workspace / "quotes.sqlite"))
        self.live_input = tk.StringVar()
        self.live_provider = tk.StringVar(value="okx")
        self.live_market = tk.StringVar(value="CRYPTO_SPOT")
        self.live_instrument = tk.StringVar(value="BTC-USDT")
        self.live_auto = tk.BooleanVar(value=False)
        self.live_info = tk.StringVar(value="未采集；自动刷新默认关闭。")
        self.live_result = None
        self.chooser(p, "独立报价数据库", self.live_db, ".sqlite")
        self.chooser(p, "授权本地报价 JSON", self.live_input, ".json")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        for label, variable, width in (
            ("来源", self.live_provider, 17),
            ("市场", self.live_market, 15),
            ("标的", self.live_instrument, 16),
        ):
            ttk.Label(row, text=label).pack(side="left")
            ttk.Entry(row, textvariable=variable, width=width).pack(side="left", padx=8)
        row = ttk.Frame(p)
        row.pack(fill="x", pady=5)
        self.button(row, "获取 OKX 公开快照", self.live_fetch, side="left")
        self.button(row, "导入本地报价", self.live_import, side="left", padx=8)
        self.button(row, "查看缓存与健康", self.live_refresh, side="left")
        ttk.Checkbutton(row, text="本页可见时每 5 秒刷新", variable=self.live_auto).pack(side="left", padx=12)
        ttk.Label(p, textvariable=self.live_info, wraplength=950).pack(anchor="w", pady=8)
        self.live_table = self.table(p, {"field": "行情与健康指标", "value": "值"}, 12)
        self.live_table.column("field", width=250, anchor="w")
        self.live_table.column("value", width=620, anchor="w")

    def live_args(self):
        if not self.live_db.get().strip():
            raise ValueError("请选择独立报价数据库")
        return (
            Path(self.live_db.get()).expanduser(),
            self.live_provider.get(),
            self.live_market.get(),
            self.live_instrument.get(),
        )

    def live_fetch(self):
        try:
            if self.offline:
                raise ValueError("离线模式禁用公开行情访问")
            db, provider, market, instrument = self.live_args()
            if provider != "okx" or market != "CRYPTO_SPOT":
                raise ValueError("现有在线适配器仅支持 OKX 公开现货；其他市场请导入授权报价")
        except ValueError as exc:
            self.live_auto.set(False)
            self.status.set(str(exc))
            return
        self.start(
            "获取只读行情",
            lambda: svc.invoke(
                "live-poll", "--db", db, "--instrument", instrument, "--create", accepted_statuses=(0, 3)
            ),
            self.show_live,
        )

    def live_import(self):
        try:
            db, _, _, _ = self.live_args()
            if not self.live_input.get().strip():
                raise ValueError("请选择授权本地报价 JSON")
            source = Path(self.live_input.get()).expanduser()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "导入本地授权报价",
            lambda: svc.invoke("live-import", "--db", db, "--input", source, "--create", accepted_statuses=(0, 3)),
            self.show_live_import,
        )

    def show_live_import(self, result):
        provider, market, instrument = result["stream"].split("|")
        self.live_provider.set(provider)
        self.live_market.set(market)
        self.live_instrument.set(instrument)
        self.live_auto.set(False)
        self.show_live(result)

    def live_refresh(self):
        try:
            db, provider, market, instrument = self.live_args()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "本地行情健康检查",
            lambda: svc.invoke(
                "live-status", "--db", db, "--provider", provider, "--market", market, "--instrument", instrument
            ),
            self.show_live,
        )

    def live_tick(self):
        if self.live_auto.get() and not self.offline and not self.busy and self.tabs.select() == str(self.live_tab):
            self.live_fetch()
        self.root.after(5000, self.live_tick)

    def show_live(self, result):
        self.live_result = result
        q = result.get("quote") or {}
        labels = {
            "fresh_snapshot": "新鲜快照",
            "delayed": "延迟",
            "stale": "陈旧",
            "degraded_cached": "异常 / 仅旧缓存",
            "not_observed": "未采集",
            "clock_skew": "时钟异常",
        }
        state = labels.get(result["status"], result["status"])
        self.live_info.set(
            f"{state} · {result['last_result']} · {result['stream']}"
            f"\n历史快照 {result['samples']} 条；真实可用性以来源时间和授权为准"
        )
        if result["last_result"] == "http_403":
            self.live_auto.set(False)
        if result["skip_reason"] or result["last_result"] not in {"accepted", "duplicate"}:
            self.status.set(f"行情未刷新：{result['skip_reason'] or result['last_result']}；仅显示已有缓存。")
        elif not result["fresh_for_display"]:
            self.status.set(f"行情已核验但非新鲜状态：{state}。")
        from datetime import UTC, datetime

        def stamp(ms):
            return datetime.fromtimestamp(ms / 1000, UTC).isoformat() if ms is not None else "—"

        rows = [
            ("首选来源 / 观测方式", result["feed_mode"]),
            ("最新价 / 买一 / 卖一", f"{q.get('last', '—')} / {q.get('bid', '—')} / {q.get('ask', '—')}"),
            ("币种", q.get("currency")),
            ("来源 UTC 时点", stamp(q.get("source_time_ms"))),
            ("本机观测 UTC", stamp(result["observed_at_ms"])),
            ("数据年龄 (ms)", result["quote_age_ms"]),
            ("声明延迟 (ms)", q.get("declared_delay_ms")),
            ("往返延迟 (ms)", result["round_trip_ms"]),
            ("最近成功 UTC", stamp(result["last_success_ms"])),
            ("连续异常", result["consecutive_failures"]),
            ("下次允许访问 UTC", stamp(result["next_allowed_ms"]) if result["next_allowed_ms"] else "—"),
            ("跳过原因", result["skip_reason"] or "—"),
            ("交易权限", "无"),
        ]
        self.fill(self.live_table, rows)

    def make_strategy(self):
        from .factor_family import default_catalog

        p = self.strategy_tab
        self.title(
            p,
            "安全策略工坊",
            "白名单表达式：只读已完成收盘，指标全预热后才生成信号，下一开盘模拟。参数研究仅在训练区选参。",
        )
        self.dsl_expression = tk.StringVar(value="close > sma(p_period) and momentum(5) > 0")
        self.dsl_params = tk.StringVar(value='{"p_period":10}')
        self.dsl_grid = tk.StringVar(value='{"p_period":[5,10,20]}')
        self.dsl_catalog = tk.StringVar(value=json.dumps(default_catalog(), separators=(",", ":")))
        self.dsl_info = tk.StringVar(value="使用 01 页行情、02 页风控、03 页训练/测试窗口；默认人工数据示例。")
        self.dsl_result = None
        for label, variable in (
            ("策略表达式", self.dsl_expression),
            ("单次参数 JSON", self.dsl_params),
            ("候选网格 JSON", self.dsl_grid),
            ("多因子目录 JSON", self.dsl_catalog),
        ):
            row = ttk.Frame(p)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=label, width=19).pack(side="left")
            ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Label(
            p,
            text="支持 close、sma / ema / momentum / rsi / volatility / lag；比较、and / or / not。禁止任意代码、未来数据。",
            wraplength=950,
            style="Muted.TLabel",
        ).pack(anchor="w", pady=6)
        row = ttk.Frame(p)
        row.pack(fill="x", pady=4)
        self.button(row, "表达式回测并复验", self.run_strategy, side="left")
        self.button(row, "训练选参与双成本样本外复验", lambda: self.run_strategy(study=True), side="left", padx=8)
        self.button(row, "参数平台稳健性", lambda: self.run_strategy(study=True, robust=True), side="left")
        self.button(
            row, "多因子策略族", lambda: self.run_strategy(study=True, robust=True, family=True), side="left", padx=8
        )
        learning_row = ttk.Frame(p)
        learning_row.pack(fill="x", pady=3)
        self.button(learning_row, "CGK 学习本次训练（可选）", self.learn_factor_family, side="left")
        ttk.Label(learning_row, text="每次最多 32 条新训练回执，从不学习本折留出结果。").pack(side="left", padx=8)
        self.button(learning_row, "探索性外部验证…", self.choose_external, side="left", padx=8)
        explore_row = ttk.Frame(p)
        explore_row.pack(fill="x", pady=3)
        self.button(explore_row, "CGK 主动探索 4 次", self.run_exploration, side="left")
        self.button(explore_row, "复验并冻结训练候选", lambda: self.run_exploration(seal=True), side="left", padx=8)
        self.button(explore_row, "探索性候选复验…", self.choose_exploration_review, side="left", padx=8)
        ttk.Label(explore_row, text="01 页行情全为训练。").pack(side="left", padx=8)
        commit_row = ttk.Frame(p)
        commit_row.pack(fill="x", pady=3)
        self.bind_sealed_training = tk.BooleanVar(value=False)
        self.button(commit_row, "预登记外部样本…", self.choose_external_commitment, side="left")
        ttk.Checkbutton(commit_row, text="绑定已冻结训练", variable=self.bind_sealed_training).pack(side="left", padx=6)
        self.button(commit_row, "首次结果 / 复验", self.run_external_first, side="left", padx=5)
        ttk.Label(p, textvariable=self.dsl_info, wraplength=950).pack(anchor="w", pady=8)
        self.dsl_table = self.table(
            p,
            {
                "name": "样本 / 情景",
                "strategy": "策略",
                "return": "模拟收益率",
                "drawdown": "回撤",
                "fills": "成交笔数",
                "risk": "风控停止",
            },
            12,
        )
        self.dsl_table.column("name", width=170)
        self.dsl_table.column("strategy", width=170)

    def run_strategy(self, *, study=False, robust=False, family=False):
        try:
            csv, profile = self.source()
            config = Config(**{key: var.get() for key, var in self.params.items()})
            train, test, gap = (int(x.get()) for x in (self.train, self.test, self.gap))
            expression = self.dsl_expression.get()
            params = self.dsl_grid.get() if study else self.dsl_params.get()
            catalog = self.dsl_catalog.get() if family else None
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "策略表达式研究",
            lambda: svc.strategy_experiment(
                self.workspace,
                csv,
                profile,
                expression,
                params,
                config,
                study=study,
                robust=robust,
                family_catalog_json=catalog,
                train=train,
                test=test,
                gap=gap,
            ),
            self.show_strategy,
        )

    def run_exploration(self, *, seal=False):
        try:
            csv, profile = self.source()
            config = Config(**{key: var.get() for key, var in self.params.items()})
            catalog = self.dsl_catalog.get()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "CGK主动探索训练",
            lambda: svc.explore_family(
                self.workspace, csv, profile, catalog, config, budget=0 if seal else 4, seal=seal
            ),
            self.show_exploration,
        )

    def show_exploration(self, result):
        self.explore_result = result
        self.dsl_result = None
        self.refresh_history()
        self.tabs.select(self.strategy_tab)
        r = result["report"]
        self.dsl_info.set(
            f"CGK训练探索 · 本次新增 {r['new_probes']} / 剩余 {r['remaining_candidates']} 候选 · {'已冻结' if r['sealed'] else '训练候选未冻结'} · 不访问留出。\n{result['path']}"
        )
        for key, label in (
            ("name", "策略族"),
            ("strategy", "候选 / CGK原因"),
            ("return", "双成本收益"),
            ("drawdown", "基准回撤"),
            ("fills", "双成本成交"),
            ("risk", "训练门禁"),
        ):
            self.dsl_table.heading(key, text=label)
        rows = [
            (
                x["family"],
                f"{x['index']} / {x['reason']}",
                pct(x["double_cost"]["net_return"]),
                pct(x["base"]["max_drawdown"]),
                x["double_cost"]["fills"],
                "通过" if x["eligible"] else "拒绝",
            )
            for x in r["probes"]
        ]
        self.fill(self.dsl_table, rows)

    def choose_exploration_review(self):
        r = getattr(self, "explore_result", None)
        if not r or not r["report"]["sealed"] or not r["report"]["sealed"]["review_hypothesis"]:
            self.status.set("先冻结合格候选，再选择匹配封存文件的外部清单")
            return
        manifest = filedialog.askopenfilename(
            title="选择与 sealed-hypothesis.json 一致的外部清单", filetypes=[("JSON", "*.json")]
        )
        if manifest:
            self.run_exploration_review(Path(manifest))

    def run_exploration_review(self, manifest):
        training = self.explore_result["path"]
        self.start(
            "冻结候选独立复验",
            lambda: svc.exploration_review(self.workspace, training, manifest),
            self.show_exploration_review,
        )

    def show_exploration_review(self, result):
        self.explore_review_result = result
        self.show_external({**result, "report": result["report"]["validation"]})
        self.dsl_info.set("已冻结候选，外部验证未输入CGK · " + self.dsl_info.get())

    def choose_external_commitment(self):
        manifest = filedialog.askopenfilename(
            parent=self.root, title="选择尚未查看结果的固定外部样本清单", filetypes=[("JSON", "*.json")]
        )
        if not manifest:
            return
        training = None
        if self.bind_sealed_training.get():
            result = getattr(self, "explore_result", None)
            if not result or not result["report"]["sealed"] or not result["report"]["sealed"]["review_hypothesis"]:
                self.status.set("先冻结合格训练候选")
                return
            training = result["path"]
        self.run_external_commitment(Path(manifest), training=training)

    def run_external_commitment(self, manifest, *, training=None):
        self.start(
            "外部样本预登记",
            lambda: svc.commit_external_experiment(self.workspace, manifest, training),
            self.show_external_commitment,
        )

    def run_external_first(self):
        result = getattr(self, "external_commit_result", None)
        if not result:
            self.status.set("先预登记外部样本")
            return
        self.start(
            "外部首次结果",
            lambda: svc.reopen_committed_external(result["path"], evaluate=True),
            self.show_external_commitment,
        )

    def show_external_commitment(self, result):
        self.external_commit_result = result
        c = result["commitment"]
        if result["receipt"] is not None:
            self.show_external({**result, "report": result["receipt"]["validation"]})
            self.dsl_info.set("本地首次结果已锁定，只能原承诺复验；不代表外部独立认证 · " + self.dsl_info.get())
            return
        self.tabs.select(self.strategy_tab)
        self.refresh_history()
        self.dsl_result = None
        self.fill(self.dsl_table, [])
        self.dsl_info.set(
            f"外部样本预登记已锁定 · 承诺摘要 {c['commitment_sha256'][:16]} · 尚未计算结果；本地承诺不等于外部独立证明。\n{result['path']}"
        )

    def choose_external(self):
        manifest = filedialog.askopenfilename(title="选择已冻结的外部验证 JSON 目录", filetypes=[("JSON", "*.json")])
        if manifest:
            self.run_external(Path(manifest))

    def run_external(self, manifest):
        self.start("外部统计验证", lambda: svc.external_experiment(self.workspace, manifest), self.show_external)

    def show_external(self, result):
        self.external_result = result
        self.refresh_history()
        self.tabs.select(self.strategy_tab)
        self.dsl_result = None
        report = result["report"]
        for key, label in (
            ("name", "假设"),
            ("strategy", "Holm 条件检验"),
            ("return", "胜"),
            ("drawdown", "负"),
            ("fills", "无成交样本"),
            ("risk", "风控停止样本"),
        ):
            self.dsl_table.heading(key, text=label)
        self.dsl_info.set(
            f"外部样本复验通过 · {len(report['episodes'])} 个样本 · {report['statistical_status']} · 独立性未由软件认证；未批准部署。\n{result['path']}"
        )
        rows = []
        for name, info in report["summary"].items():
            p = info["conditional_holm_p"]
            p_label = f"条件校正 p={p['numerator']}/{p['denominator']}" if p else "证据不足/仅描述"
            rows.append(
                (
                    name,
                    p_label,
                    f"胜 {info['wins']}",
                    f"负 {info['losses']}",
                    info["no_fill_episodes"],
                    info["risk_stopped_episodes"],
                )
            )
        self.fill(self.dsl_table, rows)

    def learn_factor_family(self):
        if not self.dsl_result or self.dsl_result["report"]["schema"] != "evoquant.factor-family-study/1":
            self.status.set("请先运行或打开已复验的多因子策略族")
            return
        path = self.dsl_result["path"]
        self.start("CGK 因子训练学习", lambda: svc.learn_family(self.workspace, path), self.show_factor_learning)

    def show_factor_learning(self, result):
        self.dsl_learning_result = result
        r = result["report"]
        blocked = r.get("quality_blocked_folds", 0)
        state = f"{blocked} 个训练窗需复核行情" if blocked else ("已完成" if r["complete"] else "可继续学习")
        self.dsl_info.set(
            f"CGK 训练回执：新增 {r['new_training_receipts']} 条 · {state} · 不摄入留出结果，不调用模型。\n{result['path']}"
        )

    def show_strategy(self, result):
        self.dsl_result = result
        for key, label in (
            ("name", "样本 / 情景"),
            ("strategy", "策略"),
            ("return", "模拟收益率"),
            ("drawdown", "回撤"),
            ("fills", "成交笔数"),
            ("risk", "风控停止"),
        ):
            self.dsl_table.heading(key, text=label)
        self.refresh_history()
        self.tabs.select(self.strategy_tab)
        report = result["report"]
        rows = []

        def row(label, name, metrics):
            rows.append(
                (
                    label,
                    name,
                    pct(metrics["net_return"]),
                    pct(metrics["max_drawdown"]),
                    metrics["fills"],
                    "是" if metrics["risk_stopped"] else "否",
                )
            )

        if report["schema"] == "evoquant.expression-run/1":
            metadata = report["strategy"]
            self.dsl_info.set(
                f"复验通过 · 指标预热 {metadata['warmup_closes']} 个收盘 · 仅模拟 · 零额外模型\n{result['path']}"
            )
            row("整个样本", "表达式", report["result"]["metrics"])
            for name, metrics in report["comparators"].items():
                row("整个样本", name, metrics)
        else:
            self.dsl_info.set(
                f"复验通过 · {len(report['folds'])} 折 · {report['training_trials']} 次训练 / 成本试验；无合格候选保持现金。\n{result['path']}"
            )
            if "robust_protocol" in report:
                evidence = report["robust_protocol"]["paired_block_evidence"]["double_cost"]
                count = sum(f["selected_candidate"] is not None for f in report["folds"])
                self.dsl_info.set(
                    f"复验通过 · 参数平台 {count}/{len(report['folds'])} 折入选 · 双成本配对区块 {evidence.get('complete_blocks', 0)} 个 · 描述性证据，不代表统计显著。\n{result['path']}"
                )
            if "family_protocol" in report:
                family_count = report["family_protocol"]["families"]
                n = report["family_protocol"]["total_declared_candidates"]
                self.dsl_info.set(
                    f"复验通过 · {family_count} 策略族 / {n} 候选 · 同折只评估一个训练胜者或现金 · 无显著性推断。\n{result['path']}"
                )
            for i, fold in enumerate(report["folds"], 1):
                for regime in ("base", "double_cost"):
                    label = f"折 {i} · {'双倍成本' if regime == 'double_cost' else '基准成本'}"
                    selected = fold["selected_candidate"]
                    row(
                        label,
                        (fold.get("selected_family") or selected[:10]) if selected else "现金（未选中）",
                        fold["holdout"][regime]["candidate"],
                    )
                    row(label, "趋势 20 对照", fold["holdout"][regime]["trend20"])
        self.fill(self.dsl_table, rows)

    def make_vps(self):
        p = self.vps_tab
        self.title(
            p,
            "VPS 研究参考与成交复盘",
            "真实行情仅使用有权使用的本地文件；留空使用人工数据。不上网、不训练模型、不下单。",
        )
        self.vps_vars = {
            k: tk.StringVar() for k in ("history", "plan", "receipt", "fills", "contracts", "provenance", "equity")
        }
        for key, label in (
            ("history", "现货 OHLCV JSON"),
            ("plan", "冻结训练/留出计划"),
            ("receipt", "原始行情回执（可选）"),
            ("fills", "本地成交导出"),
            ("contracts", "明确合约规格"),
            ("provenance", "订单来源映射（可选）"),
        ):
            self.chooser(p, label, self.vps_vars[key], ".json")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="归因初始权益（可选）").pack(side="left")
        ttk.Entry(row, textvariable=self.vps_vars["equity"], width=10).pack(side="left", padx=5)
        self.button(row, "多时段现货验证", self.run_vps_spot, side="left", padx=5)
        self.button(row, "本地成交归因", self.run_vps_audit, side="left", padx=5)
        self.button(row, "复验本次结果", self.replay_vps, side="left", padx=5)
        self.vps_info = tk.StringVar(value="输入数据与报告全部保留在本地工作目录。")
        ttk.Label(p, textvariable=self.vps_info, wraplength=1050).pack(anchor="w", pady=5)
        self.vps_table = self.table(
            p,
            {
                "item": "区间 / 分组",
                "net": "净额 / 净收益",
                "risk": "回撤 / 毛利",
                "fees": "成本 / 手续费",
                "count": "成交数",
                "status": "状态",
            },
            9,
        )
        self.vps_table.column("item", width=270)
        self.vps_table.tag_configure("failed", foreground="#f2798b")
        self.vps_table.tag_configure("passed", foreground=ACCENT)

    def _vps_path(self, key):
        value = self.vps_vars[key].get().strip()
        return Path(value).expanduser() if value else None

    def run_vps_spot(self):
        h, p, r = (self._vps_path(k) for k in ("history", "plan", "receipt"))
        self.start("VPS 多时段冻结留出", lambda: svc.vps_spot_experiment(self.workspace, h, p, r), self.show_vps)

    def run_vps_audit(self):
        f, c, p = (self._vps_path(k) for k in ("fills", "contracts", "provenance"))
        eq = self.vps_vars["equity"].get()
        self.start("VPS 本地成交归因", lambda: svc.vps_audit_experiment(self.workspace, f, c, p, eq), self.show_vps)

    def replay_vps(self):
        if not getattr(self, "vps_result", None):
            self.status.set("先运行 VPS 研究或归因")
            return
        path = self.vps_result["path"]
        cb = (
            svc.reopen_vps_spot
            if self.vps_result["report"]["schema"] in {"evoquant.vps-spot-reference/1", "evoquant.vps-spot-reference/2", "evoquant.vps-spot-reference/3"}
            else svc.reopen_vps_audit
        )
        self.start("VPS 结果复验", lambda: cb(path), self.show_vps)

    def show_vps(self, result):
        self.vps_result = result
        self.refresh_history()
        self.tabs.select(self.vps_tab)
        r = result["report"]["reference"]
        rows = []
        if result["report"]["schema"] in {"evoquant.vps-spot-reference/1", "evoquant.vps-spot-reference/2", "evoquant.vps-spot-reference/3"}:
            winner = r["frozen_winner"]
            good = r["positive_all_stress_windows"]
            self.vps_info.set(
                f"训练候选 {r['candidate_count']} / 合格 {r['eligible_count']} · "
                f"{'全留出压力为正' if good else '未通过全留出压力门槛'} · "
                f"{'已校验原始页面' if result['report']['source']['raw_capture_verified'] else '仅声明本地数据'}"
                " · 不是盈利承诺。"
            )
            assessment = r.get("assessment")
            if assessment:
                self.vps_info.set(
                    self.vps_info.get()
                    + f" · 独立判定 {assessment['passing_windows']}/{assessment['evaluated_windows']} 窗通过"
                    " · 禁止自动采用或计为学习成功"
                )
                axis_names = {
                    "base_profit": "原成本盈利",
                    "stress_profit": "压力盈利",
                    "base_excess_equal_weight": "原成本超等权",
                    "stress_excess_equal_weight": "压力超等权",
                    "drawdown_within_cap": "回撤上限",
                    "sufficient_fills": "最低成交数",
                }
                if "within_liquidity" in assessment["axes"]:
                    axis_names["within_liquidity"] = "前日成交量限制"
                for name, value in assessment["axes"].items():
                    rows.append(
                        (
                            "总判定 · " + axis_names.get(name, name),
                            "—",
                            "—",
                            "—",
                            "—",
                            "通过" if value is True else "失败" if value is False else "未评估",
                        )
                    )
                for i, window in enumerate(assessment["windows"], 1):
                    axes = window.get("axes", window)
                    for name, axis_name in axis_names.items():
                        value = axes.get(name)
                        excess_key = {
                            "base_excess_equal_weight": "base_excess_over_equal_weight",
                            "stress_excess_equal_weight": "stress_excess_over_equal_weight",
                        }.get(name)
                        excess = window.get(excess_key) if excess_key else None
                        rows.append(
                            (
                                f"留出 {i} · {axis_name}",
                                f"{excess:+.2%}" if excess is not None else "—",
                                "—",
                                "—",
                                "—",
                                "通过" if value is True else "失败" if value is False else "未评估",
                            )
                        )
            else:
                self.vps_info.set(self.vps_info.get() + " · 旧报告仅旧门槛，未执行新版独立判定")
            if winner:
                rows.append(
                    (
                        "训练冻结胜者",
                        f"{winner['base_return']:.2%}",
                        f"{winner['max_drawdown']:.2%}",
                        f"压力 {winner['stress_return']:.2%}",
                        winner["n_fills"],
                        "训练限定",
                    )
                )
            for k, window in enumerate(r["holdouts"], 1):
                for name, run in (window["strategy"] or {}).items():
                    rows.append(
                        (
                            f"留出 {k} · {name}",
                            f"{run['total_return']:.2%}",
                            f"{run['max_dd']:.2%}",
                            f"{run['ledger']['fees']:.4f}",
                            run["n_fills"],
                            "固定参数",
                        )
                    )
                if window["strategy"] is None:
                    rows.append((f"留出 {k} · 现金", "0%", "0%", "0", 0, "无合格候选"))
                for name, x in window["comparators"].items():
                    rows.append(
                        (f"留出 {k} · {name}", f"{x['total_return']:.2%}", f"{x['max_dd']:.2%}", "—", "—", "固定对照")
                    )
        else:
            self.vps_info.set(
                f"共 {r['n_fills']} 笔 · 来源不明 {r['unknown_fill_share']:.1%} · "
                "已核对品种与模块净额；仅成交报告，不代表账户收益。"
            )
            for label, groups in (
                ("合计", {"总账": r["total"]}),
                ("模块", r["by_module"]),
                ("标的", r["by_inst"]),
                ("周", r["by_week"]),
            ):
                for key, x in groups.items():
                    rows.append(
                        (
                            f"{label} · {key}",
                            f"{x['net']:.4f}",
                            f"{x['gross']:.4f}",
                            f"{x['fee']:.4f}",
                            x["n"],
                            "来源不明" if key == "unknown" else "归因",
                        )
                    )
        self.fill(self.vps_table, rows)
        for child in self.vps_table.get_children():
            state = self.vps_table.item(child, "values")[-1]
            if state == "失败":
                self.vps_table.item(child, tags=("failed",))
            elif state == "通过":
                self.vps_table.item(child, tags=("passed",))

    def make_batch(self):
        p = self.batch_tab
        self.title(
            p, "VPS 本地批量研究", "冻结授权的本地输入 · SQLite 逐任务保存 · 中断后续接 pending，不重算已完成任务。"
        )
        self.batch_manifest = tk.StringVar()
        self.batch_db = tk.StringVar(value=str(self.workspace / "vps-batch.sqlite"))
        self.batch_limit = tk.StringVar(value="1")
        self.batch_result = None
        self.chooser(p, "批处理清单 JSON", self.batch_manifest, ".json")
        self.chooser(p, "任务数据库", self.batch_db, ".sqlite")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=6)
        ttk.Label(row, text="每轮最多任务").pack(side="left")
        ttk.Entry(row, textvariable=self.batch_limit, width=6).pack(side="left", padx=6)
        self.button(row, "冻结新批次", self.batch_create, side="left", padx=4)
        self.button(row, "运行 / 续接", self.batch_run, side="left", padx=4)
        self.button(row, "检查持久任务", self.batch_refresh, side="left", padx=4)
        self.button(row, "导出选中结果", self.batch_choose_export, side="left", padx=4)
        self.batch_info = tk.StringVar(value="等待清单或现有数据库；无模型调用、无自动部署。")
        ttk.Label(p, textvariable=self.batch_info, wraplength=760).pack(anchor="w", pady=6)
        self.batch_table = self.table(
            p, {"id": "任务 ID", "kind": "类型", "state": "状态", "result": "结果摘要", "error": "失败原因"}, 10
        )
        self.batch_table.column("id", width=140)
        self.batch_table.column("error", width=300, anchor="w")
        self.batch_table.tag_configure("failed", foreground="#f2798b")
        self.batch_table.tag_configure("completed", foreground=ACCENT)

    def batch_path(self):
        if not self.batch_db.get().strip():
            raise ValueError("请选择批处理数据库")
        return Path(self.batch_db.get()).expanduser()

    def batch_create(self):
        try:
            db = self.batch_path()
            if not self.batch_manifest.get().strip():
                raise ValueError("请选择本地批任务清单")
            manifest = Path(self.batch_manifest.get()).expanduser()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "VPS 冻结批次", lambda: svc.invoke("vps-batch-create", "--manifest", manifest, "--db", db), self.show_batch
        )

    def batch_run(self):
        try:
            db = self.batch_path()
            limit = int(self.batch_limit.get())
            if not 1 <= limit <= 16:
                raise ValueError("每轮任务数须为 1–16")
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "VPS 运行 / 续接", lambda: svc.invoke("vps-batch-run", "--db", db, "--max-tasks", limit), self.show_batch
        )

    def batch_refresh(self):
        try:
            db = self.batch_path()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start("VPS 持久批次核验", lambda: svc.invoke("vps-batch-status", "--db", db), self.show_batch)

    def show_batch(self, result):
        self.batch_result = result
        self.tabs.select(self.batch_tab)
        c = result["counts"]
        self.batch_info.set(
            f"冻结批次 {result['batch_sha256'][:16]} · 共 {result['total']} 项 · "
            f"等待 {c['pending']} / 完成 {c['completed']} / 失败 {c['failed']} · 模型调用 0"
        )
        rows = [
            (
                t["id"],
                t["kind"],
                t["state"],
                (t["result_sha256"] or "—")[:16],
                t["error"]["message"] if t["error"] else "—",
            )
            for t in result["tasks"]
        ]
        self.fill(self.batch_table, rows)
        for row, task in zip(self.batch_table.get_children(), result["tasks"]):
            self.batch_table.item(row, tags=(task["state"],))

    def batch_choose_export(self):
        selected = self.batch_table.selection()
        if not selected:
            self.status.set("请选择已完成的任务")
            return
        task, _, state, *_ = self.batch_table.item(selected[0], "values")
        if state != "completed":
            self.status.set("只有已完成任务有结果可导出")
            return
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            self.batch_export(task, Path(path))

    def batch_export(self, task, path):
        try:
            db = self.batch_path()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "VPS 导出已核验结果",
            lambda: svc.invoke("vps-batch-export", "--db", db, "--task", task, "--out", path),
            lambda _: self.status.set("结果已导出；原数据库及记录不变"),
        )

    def make_swap(self):
        p = self.swap_tab
        self.title(p, "永续合约离线研究", "线性 USDT 合约的下一开盘模拟；不连接券商。留空仅为人工演示。")
        self.swap_manifest = tk.StringVar()
        self.chooser(p, "合约数据清单 JSON", self.swap_manifest, ".json")
        self.swap_window_plan = tk.StringVar()
        self.chooser(p, "固定分窗计划（可选）", self.swap_window_plan, ".json")
        row = ttk.Frame(p)
        row.pack(fill="x", pady=6)
        self.button(row, "训练筛选 / 固定留出", self.run_swap, side="left")
        self.button(row, "多时段固定留出", self.run_swap_window, side="left", padx=8)
        self.button(row, "复验本次结果", self.replay_swap, side="left", padx=8)
        self.button(row, "CGK 学习训练回执（可选）", self.learn_swap, side="left", padx=8)
        self.swap_info = tk.StringVar(value="先选清单或人工演示。")
        ttk.Label(p, textvariable=self.swap_info, wraplength=950).pack(anchor="w", pady=6)
        self.swap_table = self.table(
            p,
            {
                "segment": "区间 / 成本",
                "net": "净收益",
                "dd": "回撤",
                "fees": "手续费",
                "funding": "资金费",
                "turnover": "换手",
                "fills": "模拟成交",
            },
            10,
        )
        self.swap_attribution = self.table(
            p,
            {
                "asset": "标的（末留出原成本）",
                "gross": "已实现毛利",
                "unreal": "未实现",
                "fees": "费",
                "funding": "资金费",
                "net": "贡献净额",
            },
            4,
        )

    def run_swap(self):
        manifest = Path(self.swap_manifest.get()).expanduser() if self.swap_manifest.get().strip() else None
        self.start("离线合约研究", lambda: svc.swap_experiment(self.workspace, manifest), self.show_swap)

    def run_swap_window(self):
        manifest = Path(self.swap_manifest.get()).expanduser() if self.swap_manifest.get().strip() else None
        plan = Path(self.swap_window_plan.get()).expanduser() if self.swap_window_plan.get().strip() else None
        self.start(
            "合约多时段固定留出", lambda: svc.swap_window_experiment(self.workspace, manifest, plan), self.show_swap
        )

    def replay_swap(self):
        if not getattr(self, "swap_result", None):
            self.status.set("先运行合约研究")
            return
        cb = (
            svc.reopen_swap_window
            if self.swap_result["report"]["schema"] == "evoquant.swap-window-report/1"
            else svc.reopen_swap
        )
        self.start("合约研究复验", lambda: cb(self.swap_result["path"]), self.show_swap)

    def learn_swap(self):
        if not getattr(self, "swap_result", None):
            self.status.set("先运行合约研究")
            return
        if self.swap_result["report"]["schema"] != "evoquant.linear-swap-research/1":
            self.status.set("多时段留出仅供研究，不写入 CGK。")
            return
        path = self.swap_result["path"]
        self.start(
            "CGK 合约训练门禁学习",
            lambda: svc.swap_learning(path, path / "training.sqlite"),
            lambda receipt: self.swap_info.set(
                f"训练回执 {receipt['total_receipts']}/{receipt['expected']}；未学习留出，零模型 Token。"
            ),
        )

    def show_swap(self, result):
        self.swap_result = result
        self.refresh_history()
        self.tabs.select(self.swap_tab)
        r = result["report"]
        self.swap_info.set(
            f"{r['source']} / {r['vintage']} · 训练选择 {r['selection']['factor']} "
            f"({r['selection']['lookback']}) · 逐事件对账复验成功；留出仅探索，不证明盈利。"
        )
        rows = []
        windows = r.get("windows")
        evals = (
            [(f"固定留出 {i + 1}", w["runs"]) for i, w in enumerate(windows)]
            if windows
            else [("固定留出", r["holdout"])]
        )
        if windows:
            self.swap_info.set(
                self.swap_info.get()
                + (" · 全窗双成本为正" if r["all_windows_positive_cost_stress"] else " · 未通过全窗压力门槛")
            )
        for label, runs in [(t["candidate"]["factor"] + " 训练", t["runs"]) for t in r["training"]] + evals:
            for x in runs:
                rows.append(
                    (
                        f"{label} ×{x['stress']}",
                        f"{Decimal(x['net_return']):.2%}",
                        f"{Decimal(x['max_drawdown']):.2%}",
                        f"{Decimal(x['fees']):.4f}",
                        f"{Decimal(x['funding']):.4f}",
                        f"{Decimal(x['turnover']):.2f}",
                        x["fills"],
                    )
                )
        self.fill(self.swap_table, rows)
        self.fill(
            self.swap_attribution,
            [
                (sym, *(f"{Decimal(a[k]):.4f}" for k in ("gross", "unrealized", "fees", "funding", "net")))
                for sym, a in evals[-1][1][0]["attribution"].items()
            ],
        )

    def make_portfolio(self):
        p = self.portfolio_tab
        self.title(
            p,
            "多资产、多策略组合与结构挖掘",
            "同币种共享现金、动态权重、先卖后买、组合级风控。留空使用人工数据。挖掘只使用 01 页训练行情。",
        )
        self.portfolio_manifest = tk.StringVar()
        self.portfolio_study = tk.StringVar()
        self.mining_catalog = tk.StringVar()
        self.chooser(p, "组合清单 JSON", self.portfolio_manifest, ".json")
        self.chooser(p, "配置研究 JSON（可选）", self.portfolio_study, ".json")
        self.chooser(p, "因子语法 JSON（可选）", self.mining_catalog, ".json")
        controls = ttk.Frame(p)
        controls.pack(fill="x", pady=3)
        self.portfolio_mode = tk.StringVar(value="清单原设置")
        self.portfolio_interval = tk.StringVar()
        self.portfolio_cap = tk.StringVar()
        ttk.Label(controls, text="权重规则").pack(side="left")
        ttk.Combobox(
            controls,
            textvariable=self.portfolio_mode,
            values=("清单原设置", "fixed", "equal_active", "inverse_volatility", "greedy_min_variance", "multifactor_rotation"),
            state="readonly",
            width=22,
        ).pack(side="left", padx=5)
        for label, var in (("再平衡间隔", self.portfolio_interval), ("单资产上限(0–1)", self.portfolio_cap)):
            ttk.Label(controls, text=label).pack(side="left", padx=4)
            ttk.Entry(controls, textvariable=var, width=7).pack(side="left", padx=4)
        bar = ttk.Frame(p)
        bar.pack(fill="x", pady=4)
        self.button(bar, "组合配置回测", self.run_portfolio, side="left")
        self.button(bar, "训练优化与样本外", lambda: self.run_portfolio(study=True), side="left", padx=8)
        self.button(bar, "自动挖掘策略结构", self.run_mining, side="left", padx=8)
        self.compose_plan = tk.StringVar()
        row = ttk.Frame(p)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text="挖掘→组合计划").pack(side="left")
        ttk.Entry(row, textvariable=self.compose_plan).pack(side="left", fill="x", expand=True, padx=5)
        self.button(row, "浏览…", self.choose_compose_plan, side="left")
        self.button(row, "冻结组合", self.run_compose, side="left", padx=5)
        self.button(row, "首次结果 / 复验", self.run_composed_result, side="left", padx=5)
        self.portfolio_info = tk.StringVar(value="输入或选择冻结清单，或直接用人工演示；不连接券商。")
        ttk.Label(p, textvariable=self.portfolio_info, wraplength=1050).pack(anchor="w", pady=5)
        self.portfolio_canvas = tk.Canvas(p, height=112, bg=BG, highlightthickness=0)
        self.portfolio_canvas.pack(fill="x", pady=4)
        self.portfolio_table = self.table(
            p, {"name": "项目", "kind": "配置", "ret": "净收益", "risk": "回撤", "fills": "成交", "status": "状态"}, 6
        )
        self.portfolio_table.column("kind", width=300)

    def choose_compose_plan(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON", "*.json")])
        if path:
            self.compose_plan.set(path)

    def run_compose(self):
        plan = Path(self.compose_plan.get()).expanduser() if self.compose_plan.get().strip() else None
        self.start(
            "冻结挖掘→组合计划", lambda: svc.compose_portfolio_experiment(self.workspace, plan), self.show_composed
        )

    def run_composed_result(self):
        result = getattr(self, "composed_result", None)
        if not result:
            self.status.set("先冻结挖掘组合计划")
            return
        self.start("冻结组合首次评估", lambda: svc.run_composed_portfolio(result["path"]), self.show_composed)

    def show_composed(self, result):
        self.composed_result = result
        if result["report"] is not None:
            self.show_portfolio({**result, "report": result["report"]["portfolio"]})
            self.portfolio_info.set("已锁定组合首次结果，只能按同一清单复验 · " + self.portfolio_info.get())
            return
        self.tabs.select(self.portfolio_tab)
        self.refresh_history()
        self.portfolio_canvas.delete("all")
        c = result["commitment"]["commitment"]
        self.portfolio_canvas.create_text(15, 35, text="组合和样本已冻结；尚未计算外部收益。", anchor="w", fill=MUTED)
        for key, label in (
            ("name", "资产"),
            ("kind", "策略袖套"),
            ("ret", "合格数量"),
            ("risk", "训练截止"),
            ("fills", "配置"),
            ("status", "状态"),
        ):
            self.portfolio_table.heading(key, text=label)
        rows = [
            (
                a["symbol"],
                " / ".join(s["spec"]["expression"] for s in a["sleeves"]),
                len(a["selected_candidates"]),
                a["training_cutoff"],
                len(a["sleeves"]),
                "现金" if a["cash_only"] else "已锁定",
            )
            for a in c["assets"]
        ]
        self.fill(self.portfolio_table, rows)
        self.portfolio_info.set(
            f"冻结通过 · {len(c['assets'])} 资产 · 截止 {c['training_cutoff']} · 摘要 {result['commitment']['commitment_sha256'][:16]} · 未计算结果。\n{result['path']}"
        )

    def run_portfolio(self, *, study=False):
        manifest = Path(self.portfolio_manifest.get()).expanduser() if self.portfolio_manifest.get().strip() else None
        study_path = Path(self.portfolio_study.get()).expanduser() if self.portfolio_study.get().strip() else None
        overrides = {}
        try:
            if self.portfolio_mode.get() != "清单原设置":
                overrides["allocation_mode"] = self.portfolio_mode.get()
            if self.portfolio_interval.get().strip():
                overrides["rebalance_every"] = int(self.portfolio_interval.get())
            if self.portfolio_cap.get().strip():
                overrides["max_asset_weight"] = self.portfolio_cap.get().strip()
        except ValueError:
            self.status.set("再平衡间隔应为整数")
            return
        self.start(
            "组合研究",
            lambda: svc.portfolio_experiment(
                self.workspace, manifest, study=study, study_path=study_path, overrides=overrides
            ),
            self.show_portfolio,
        )

    def show_portfolio(self, result):
        self.portfolio_result = result
        self.tabs.select(self.portfolio_tab)
        self.refresh_history()
        r = result["report"]
        if "results" in r:
            self.dashboard.accept(portfolio_snapshot(result))
        self.portfolio_canvas.delete("all")
        rows = []
        for key, label in (
            ("name", "项目"),
            ("kind", "配置"),
            ("ret", "模拟净收益"),
            ("risk", "回撤"),
            ("fills", "成交"),
            ("status", "状态"),
        ):
            self.portfolio_table.heading(key, text=label)
        if "results" in r:
            colors = {
                "base": "#64d9bd",
                "double_cost": "#e6b968",
                "equal_hold_benchmark": "#a89de7",
                "equal_hold_double_cost": "#93a6b8",
            }
            width = max(700, self.portfolio_canvas.winfo_width())
            equity = [x["equity_minor"] for val in r["results"].values() for x in val["curve"]]
            low, high = min(equity), max(equity)
            span = max(1, high - low)
            for name, val in r["results"].items():
                m = val["metrics"]
                rows.append(
                    (
                        name,
                        r["manifest"]["allocation_mode"] if not name.startswith("equal_hold") else "等权持有",
                        pct(m["net_return"]),
                        pct(m["max_drawdown"]),
                        m["fills"],
                        "风控停止" if m["risk_stopped"] else f"标记超限 {m['marked_cap_breach_sessions']}",
                    )
                )
                points = []
                for i, x in enumerate(val["curve"]):
                    points.extend(
                        (
                            15 + i * (width - 30) / max(1, len(val["curve"]) - 1),
                            100 - (x["equity_minor"] - low) * 85 / span,
                        )
                    )
                if len(points) >= 4:
                    self.portfolio_canvas.create_line(*points, fill=colors[name], width=2)
            self.portfolio_info.set(
                f"复验通过 · {len(r['manifest']['assets'])} 资产 · {r['results']['base']['ledger_reconciled_sessions']} 日共享账本一致 · 青/金/紫/灰：原成本/双成本/等权/双成本等权。\n{result['path']}"
            )
        else:
            for i, fold in enumerate(r["folds"], 1):
                chosen = fold["selected"]
                for key in (
                    "candidate_base",
                    "candidate_double_cost",
                    "equal_hold_benchmark",
                    "equal_hold_double_cost",
                ):
                    m = fold["holdout"][key]
                    label = (
                        chosen["mode"]
                        if chosen and key.startswith("candidate")
                        else "等权持有"
                        if key.startswith("equal_hold")
                        else "无候选，现金"
                    )
                    rows.append(
                        (
                            f"折 {i} {key}",
                            label,
                            pct(m["net_return"]) if m else "现金",
                            pct(m["max_drawdown"]) if m else "0",
                            m["fills"] if m else 0,
                            "停止" if m and m["risk_stopped"] else "仅描述",
                        )
                    )
            self.portfolio_canvas.create_text(
                15, 35, text="时序独立留出保留对照；不从测试结果反选配置。", anchor="w", fill=MUTED
            )
            self.portfolio_info.set(
                f"复验通过 · {len(r['folds'])} 折 · {r['train_trials']} 次训练配置试验 · 只作研究描述。\n{result['path']}"
            )
        self.fill(self.portfolio_table, rows)

    def run_mining(self):
        try:
            csv, profile = self.source()
            cfg = Config(**{k: v.get() for k, v in self.params.items()})
            catalog = Path(self.mining_catalog.get()).expanduser() if self.mining_catalog.get().strip() else None
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.start(
            "自动策略结构挖掘",
            lambda: svc.mining_experiment(self.workspace, csv, profile, catalog, cfg),
            self.show_mining,
        )

    def show_mining(self, result):
        self.mining_result = result
        self.tabs.select(self.portfolio_tab)
        self.refresh_history()
        self.portfolio_canvas.delete("all")
        self.portfolio_canvas.create_text(
            15, 35, text="白名单因子语法生成表达式；所有样本均训练，不声称样本外有效。", anchor="w", fill=MUTED
        )
        r = result["report"]
        for key, label in (
            ("name", "候选"),
            ("kind", "表达式"),
            ("ret", "最差训练收益"),
            ("risk", "最差回撤"),
            ("fills", "结构项"),
            ("status", "训练门禁"),
        ):
            self.portfolio_table.heading(key, text=label)
        rows = [
            (
                x["candidate"][:10],
                x["spec"]["expression"],
                pct(x["worst_training_return"]),
                pct(x["worst_training_drawdown"]),
                x["terms"],
                "通过" if x["eligible"] else "拒绝",
            )
            for x in r["records"]
        ]
        self.fill(self.portfolio_table, rows)
        self.portfolio_info.set(
            f"复验通过 · {r['candidate_count']} 结构 · {r['training_backtests']} 次训练回测 · {'训练候选已选，待独立复验' if r['selected_candidate'] else '无合格候选'}。\n{result['path']}"
        )

    def make_help(self):
        self.title(
            self.help_tab, "工作台使用说明", "01 导入并校验行情 → 02 回测 → 03 样本外 → 04 跨市场 → 05 可选 CGK。"
        )
        settings = ttk.Frame(self.help_tab, padding=(0, 0, 0, 8))
        settings.pack(fill="x")
        ttk.Checkbutton(
            settings,
            text="启动时自动检查正式版本（最多每天一次）",
            variable=self.auto_update,
            command=self.toggle_update,
        ).pack(side="left")
        ttk.Button(settings, text="立即检查", command=self.manual_update).pack(side="left", padx=8)
        self.release_button = ttk.Button(settings, text="打开正式版本", command=self.open_update, state="disabled")
        self.release_button.pack(side="left", padx=8)
        ttk.Label(
            self.help_tab,
            text="更新仅查询 GitHub 公开版本元数据，不上传行情、配置或账户；不自动安装。",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=6)
        for line in (
            "默认人工行情可立即试用；所有成交都是模拟结果。",
            "通用 CSV 表头：date,open,close,volume,tradable；日期升序，同一标的与币种。",
            "市场规则必须显式声明价格/数量增量、费用、时段及资金可用约束。实际规则需自行核实。",
            "回测信号于收盘生成，最早下一交易记录开盘执行；风险停止不保证可成交退出。",
            "本地学习记忆支持重复启动；不自动上线、不提供收益承诺、不连接资金账户。",
            "实时行情为只读快照；永续合约为离线研究。无实盘订单、资金连接或投资建议。",
            "工作目录内保存报告、原始快照与可选 SQLite；不会上传数据。",
        ):
            ttk.Label(self.help_tab, text="•  " + line, wraplength=950).pack(anchor="w", pady=9)

    def toggle_update(self):
        new = replace(self.update_settings, automatic=self.auto_update.get())
        try:
            updates.save_settings(self.update_path, new)
        except (OSError, ValueError):
            self.auto_update.set(self.update_settings.automatic)
            self.status.set("无法保存更新设置，请检查工作目录权限。")
            return
        self.update_settings = new
        if new.automatic:
            self.check_automatic_update()

    def check_automatic_update(self):
        if not self.offline and self.update_settings.due():
            self.check_update()

    def manual_update(self):
        self.tabs.select(self.help_tab)
        if self.offline:
            self.update_status.set("离线模式 · 禁用联网检查")
            return
        self.check_update()

    def check_update(self):
        if self.update_busy or self.offline:
            return
        new = replace(self.update_settings, last_attempt=int(time.time()))
        try:
            updates.save_settings(self.update_path, new)
        except (OSError, ValueError):
            self.update_status.set("无法保存检查时间 · 未联网")
            return
        self.update_settings = new
        self.update_busy = True
        self.update_status.set("正在检查更新…")

        def worker():
            try:
                result = self.update_fetcher(__version__)
            except Exception:  # noqa: BLE001
                result = updates.UpdateResult("unavailable")
            self.update_events.put(result)

        # Separate from computation queue; network outage never blocks research/exit.
        threading.Thread(target=worker, daemon=True).start()

    def poll_updates(self):
        try:
            result = self.update_events.get_nowait()
        except queue.Empty:
            self.root.after(80, self.poll_updates)
            return
        self.update_busy = False
        if result.url:
            new = replace(self.update_settings, latest_tag=result.latest, desktop_asset=result.desktop_asset)
            try:
                updates.save_settings(self.update_path, new)
                self.update_settings = new
            except (OSError, ValueError):
                pass  # The verified metadata is still useful for this session.
        self.update_result = result
        self.release_button.configure(state="normal" if result.url else "disabled")
        if result.state == "available":
            suffix = " · 有 Windows 包" if result.desktop_asset else " · 暂无已识别桌面包"
            self.update_status.set(f"发现 {result.latest}{suffix}")
            # A passive banner is enough; do not interrupt an ongoing computation.
        elif result.state == "current":
            self.update_status.set(f"正式最新 {result.latest} · 版本号相同")
        elif result.state == "ahead":
            self.update_status.set(f"本地版本领先 {result.latest}")
        else:
            cached = self.update_settings.prior_notice(__version__)
            if cached and cached.state == "available":
                self.update_result = cached
                self.release_button.configure(state="normal")
                self.update_status.set(f"更新暂不可用 · 上次发现 {cached.latest}")
            else:
                self.update_status.set("更新检查不可用 · 可离线使用")
        self.root.after(80, self.poll_updates)

    def open_update(self):
        result = self.update_result
        if result and result.url:
            webbrowser.open(result.url)

    def start(self, label, operation, on_success):
        if self.busy:
            return
        self.busy = True
        self.dashboard.task(label, "计算中")
        self.status.set(label + " · 正在计算，请稍候…")
        for button in self.buttons:
            button.configure(state="disabled")

        def worker():
            try:
                self.events.put((label, on_success, operation(), None))
            except Exception as exc:  # noqa: BLE001
                self.events.put((label, on_success, None, str(exc)))

        threading.Thread(target=worker, daemon=False).start()

    def poll(self):
        try:
            label, callback, result, error = self.events.get_nowait()
        except queue.Empty:
            self.root.after(50, self.poll)
            return
        self.busy = False
        for button in self.buttons:
            button.configure(state="normal")
        if error is not None:
            self.dashboard.task(label, "失败", finish=True)
            self.status.set(f"{label}失败：{error}")
        else:
            try:
                self.status.set(label + " · 已完成")
                callback(result)
                self.dashboard.task(label, "完成", finish=True)
            except Exception as exc:  # noqa: BLE001
                self.dashboard.task(label, "显示失败", finish=True)
                self.status.set(f"显示结果失败：{exc}")
        if self.tabs.current:
            self.root.after_idle(self.tabs.pages[self.tabs.current][0].resize)
        self.root.after(50, self.poll)

    def close(self):
        if self.busy:
            self.status.set("计算进行中，完成后再关闭，避免破坏报告。")
        else:
            self.root.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description="EvoQuant 本地桌面工作台")
    parser.add_argument("--workspace", type=Path, default=Path.home() / ".evoquant" / "runs")
    parser.add_argument("--self-test", action="store_true", help="exercise actual GUI callbacks using synthetic data")
    parser.add_argument("--receipt", type=Path, help="write GUI self-test result")
    parser.add_argument("--with-cgk", action="store_true", help="also test actual local CGK learning")
    parser.add_argument("--screenshot", type=Path, help="optional self-test screenshot (requires Pillow)")
    parser.add_argument("--offline", action="store_true", help="disable all release metadata requests")
    parser.add_argument("--check-update-only", action="store_true", help="query official release and write receipt")
    args = parser.parse_args(argv)
    if args.check_update_only:
        if not args.receipt or args.offline:
            parser.error("--check-update-only requires --receipt and network enabled")
        result = updates.fetch_update(__version__)
        args.receipt.write_text(
            f"Public release probe: {result.state} {result.latest} desktop_asset={result.desktop_asset}\n",
            encoding="utf-8",
        )
        return 0
    root = tk.Tk()
    checks = []

    def fixture_fetch(version):
        checks.append(version)
        return updates.UpdateResult("available", "v99.0.0", updates.RELEASES_URL + "/tag/v99.0.0", True)

    app = Workbench(
        root,
        args.workspace,
        update_fetcher=fixture_fetch if args.self_test else updates.fetch_update,
        offline=args.offline,
    )
    if args.self_test:
        try:
            assert (app.brand_icon.width(), app.brand_icon.height()) == (256, 256)
            assert (app.header_icon.width(), app.header_icon.height()) == (32, 32)

            def wait_for(check, action):
                action()
                end = time.monotonic() + 120
                while app.busy and time.monotonic() < end:
                    root.update()
                    time.sleep(0.025)
                root.update()
                if app.busy or "失败" in app.status.get() or not check():
                    raise RuntimeError(app.status.get())

            if not args.offline:
                # A fixture-only settings file keeps real preferences untouched.
                app.update_path = args.workspace / ".self-test-update-settings.json"
                app.update_settings = updates.UpdateSettings()
                app.auto_update.set(True)

                def wait_update_count(count):
                    end = time.monotonic() + 10
                    while (app.update_busy or len(checks) != count) and time.monotonic() < end:
                        root.update()
                        time.sleep(0.025)
                    assert not app.update_busy and checks == [__version__] * count
                    assert app.update_result.state == "available"

                # Wait for the actual scheduled startup callback.
                wait_update_count(1)
                assert not app.update_settings.due()
                assert updates.load_settings(app.update_path).prior_notice(__version__).latest == "v99.0.0"
                app.manual_update()
                wait_update_count(2)
                app.auto_update.set(False)
                app.toggle_update()
                assert not updates.load_settings(app.update_path).automatic
                app.check_automatic_update()
                assert len(checks) == 2
            # Real native navigation at minimum window size; every old page
            # remains selectable and every row can be reached by scrolling.
            root.geometry("1000x650")
            root.update()
            assert len(app.tabs.pages) == 16
            assert app.tabs.select() in app.tabs.pages
            app.tabs.select(app.dashboard_tab)
            root.update()
            assert app.dashboard.metric_values[0].get() == "—"
            for key, (page, _) in app.tabs.pages.items():
                app.tabs.buttons[key].invoke()
                root.update()
                page.resize()
                root.update_idletasks()
                assert app.tabs.select() == key and page.winfo_ismapped()
                assert page._size[0] >= page.content.winfo_reqwidth()
                assert page._size[1] >= page.content.winfo_reqheight()
                page.canvas.yview_moveto(1)
                root.update_idletasks()
                assert page.canvas.yview()[1] >= 0.999
                page.canvas.yview_moveto(0)
            app.tabs.select(app.dashboard_tab)
            wait_for(lambda: app.backtest is not None, app.dashboard_demo)
            snap = app.dashboard.snapshots["GENERIC"]
            assert app.dashboard.metric_values[0].get() == f"{snap.equity:,.2f}"
            assert app.dashboard.task_labels[0].get().endswith("完成")
            app.market_var.set(MARKETS["CN_A"])
            app.dashboard_market_changed()
            assert app.dashboard.metric_values[0].get() == "—"
            app.market_var.set(MARKETS["GENERIC"])
            app.dashboard_market_changed()
            assert app.dashboard.metric_values[0].get() == f"{snap.equity:,.2f}"
            app.dashboard.set_window("1 月")
            app.dashboard.set_window("全部")
            app.tabs.select(app.data_tab)
            wait_for(lambda: len(app.data_table.get_children()) == 200, app.preview)
            wait_for(lambda: app.backtest and len(app.metrics_table.get_children()) == 4, app.run_backtest)
            # Real native workbench callbacks exercise expression simulation and training-only grid selection.
            app.csv.set("")
            app.profile.set("")
            wait_for(lambda: app.dsl_result and len(app.dsl_table.get_children()) == 4, app.run_strategy)
            assert app.dsl_result["verified"] and app.dsl_result["report"]["strategy"]["warmup_closes"] == 10
            wait_for(
                lambda: app.dsl_result["report"]["schema"] == "evoquant.expression-study/1",
                lambda: app.run_strategy(study=True),
            )
            assert app.dsl_result["verified"] and len(app.dsl_result["report"]["folds"]) == 2
            wait_for(
                lambda: app.dsl_result["report"]["schema"] == "evoquant.expression-robust-study/1",
                lambda: app.run_strategy(study=True, robust=True),
            )
            assert app.dsl_result["verified"]
            assert "robust_protocol" in app.dsl_result["report"]
            wait_for(
                lambda: app.dsl_result["report"]["schema"] == "evoquant.factor-family-study/1",
                lambda: app.run_strategy(study=True, robust=True, family=True),
            )
            assert app.dsl_result["verified"]
            assert app.dsl_result["report"]["family_protocol"]["families"] == 3
            if args.with_cgk:
                wait_for(lambda: getattr(app, "dsl_learning_result", None) is not None, app.learn_factor_family)
                assert app.dsl_learning_result["report"]["new_training_receipts"] == 18
                wait_for(
                    lambda: app.dsl_learning_result["report"]["new_training_receipts"] == 0, app.learn_factor_family
                )
            if args.with_cgk:
                from datetime import date, timedelta
                from decimal import Decimal

                from .data import FIELDS
                from .independent_validation import write_demo
                from .report import encoded
                from .strategy_research import read_object

                # Actual GUI callbacks on a clearly artificial known monotone training path.
                old_params = {k: v.get() for k, v in app.params.items()}
                for key in ("fee_fixed", "fee_bps", "slippage_bps"):
                    app.params[key].set("0")
                training = app.workspace / "exploration-training-fixture.csv"
                rows = [",".join(FIELDS)]
                for i in range(240):
                    day = date(2019, 12, 31) - timedelta(days=239 - i)
                    price = Decimal(100) + Decimal(i) / 100
                    rows.append(f"{day},{price},{price + Decimal('0.01')},100000,1")
                training.write_text("\n".join(rows) + "\n", encoding="utf-8")
                app.csv.set(str(training))
                wait_for(lambda: getattr(app, "explore_result", None) is not None, app.run_exploration)
                assert app.explore_result["report"]["new_probes"] == 4
                wait_for(lambda: app.explore_result["report"]["remaining_candidates"] == 1, app.run_exploration)
                wait_for(lambda: app.explore_result["report"]["remaining_candidates"] == 0, app.run_exploration)
                wait_for(
                    lambda: app.explore_result["report"]["sealed"] is not None, lambda: app.run_exploration(seal=True)
                )
                sealed = app.explore_result["report"]["sealed"]
                assert app.explore_result["verified"] and sealed["review_hypothesis"] is not None
                review_manifest = write_demo(app.workspace / "sealed-review-input-fixture")
                spec = read_object(review_manifest)
                spec["hypotheses"] = [sealed["review_hypothesis"]]
                spec["training_cutoff"] = sealed["training_cutoff"]
                spec["config"] = app.explore_result["report"]["manifest"]["config"]
                review_manifest.write_bytes(encoded(spec))
                wait_for(
                    lambda: getattr(app, "explore_review_result", None) is not None,
                    lambda: app.run_exploration_review(review_manifest),
                )
                assert app.explore_review_result["verified"]
                assert app.explore_review_result["report"]["validation"]["statistical_status"] == "descriptive_only"
                app.csv.set("")
                for key, value in old_params.items():
                    app.params[key].set(value)
            from .independent_validation import write_demo

            external_manifest = write_demo(app.workspace / "external-input-fixture")
            wait_for(
                lambda: getattr(app, "external_result", None) is not None, lambda: app.run_external(external_manifest)
            )
            assert app.external_result["verified"]
            assert app.external_result["report"]["statistical_status"] == "descriptive_only"
            committed_input = write_demo(app.workspace / "committed-external-input-fixture")
            wait_for(
                lambda: getattr(app, "external_commit_result", None) is not None,
                lambda: app.run_external_commitment(committed_input),
            )
            assert app.external_commit_result["receipt"] is None
            wait_for(lambda: app.external_commit_result["receipt"] is not None, app.run_external_first)
            assert app.external_commit_result["verified"]
            wait_for(lambda: getattr(app, "portfolio_result", None) is not None, app.run_portfolio)
            assert app.portfolio_result["verified"]
            assert app.portfolio_result["report"]["results"]["base"]["ledger_reconciled_sessions"] == 240
            portfolio_view = app.dashboard.snapshots["PORTFOLIO"]
            assert app.dashboard.market == "PORTFOLIO"
            assert app.dashboard.metric_values[0].get() == f"{portfolio_view.equity:,.2f}"
            assert len(app.dashboard.holdings.get_children()) == len(portfolio_view.rows)
            wait_for(
                lambda: app.portfolio_result["report"]["schema"] == "evoquant.portfolio-study/1",
                lambda: app.run_portfolio(study=True),
            )
            assert app.portfolio_result["verified"]
            wait_for(lambda: getattr(app, "mining_result", None) is not None, app.run_mining)
            assert app.mining_result["verified"] and app.mining_result["report"]["candidate_count"] == 48
            wait_for(lambda: getattr(app, "composed_result", None) is not None, app.run_compose)
            assert app.composed_result["report"] is None
            wait_for(lambda: app.composed_result["report"] is not None, app.run_composed_result)
            assert app.composed_result["verified"]
            assert app.composed_result["report"]["portfolio"]["results"]["base"]["ledger_reconciled_sessions"] == 120
            wait_for(lambda: getattr(app, "swap_result", None) is not None, app.run_swap)
            assert app.swap_result["verified"] and len(app.swap_table.get_children()) == 8
            wait_for(lambda: "完成" in app.status.get(), app.replay_swap)
            if args.with_cgk:
                wait_for(lambda: "训练回执 3/3" in app.swap_info.get(), app.learn_swap)
            wait_for(
                lambda: app.swap_result["report"]["schema"] == "evoquant.swap-window-report/1", app.run_swap_window
            )
            assert app.swap_result["verified"] and len(app.swap_result["report"]["windows"]) == 2
            wait_for(lambda: "完成" in app.status.get(), app.replay_swap)
            wait_for(lambda: getattr(app, "vps_result", None) is not None, app.run_vps_spot)
            assert app.vps_result["verified"] and len(app.vps_result["report"]["reference"]["holdouts"]) == 2
            assert app.vps_result["report"]["schema"] == "evoquant.vps-spot-reference/3"
            assert app.vps_result["report"]["reference"]["assessment"]["learning_success_verified"] is False
            wait_for(lambda: "完成" in app.status.get(), app.replay_vps)
            wait_for(lambda: app.vps_result["report"]["schema"] == "evoquant.vps-fill-audit/1", app.run_vps_audit)
            assert app.vps_result["verified"] and app.vps_result["report"]["reference"]["n_fills"] == 4
            wait_for(lambda: "完成" in app.status.get(), app.replay_vps)
            batch_fixture = app.workspace / "vps-batch-fixture"
            svc.invoke("vps-reference-demo", "--out", batch_fixture)
            batch_manifest = batch_fixture / "batch.json"
            batch_manifest.write_text(
                json.dumps(
                    {
                        "schema": "evoquant.vps-batch/1",
                        "tasks": [
                            {"id": "spot", "kind": "spot", "history": "history.json", "plan": "plan.json"},
                            {
                                "id": "audit",
                                "kind": "audit",
                                "fills": "fills.json",
                                "contracts": "contracts.json",
                                "provenance": "provenance.json",
                                "initial_equity": 100,
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            app.batch_manifest.set(str(batch_manifest))
            wait_for(lambda: app.batch_result and app.batch_result["counts"]["pending"] == 2, app.batch_create)
            app.batch_limit.set("1")
            wait_for(lambda: app.batch_result["counts"]["completed"] == 1, app.batch_run)
            first_digest = next(t["result_sha256"] for t in app.batch_result["tasks"] if t["state"] == "completed")
            wait_for(lambda: app.batch_result["counts"]["completed"] == 2, app.batch_run)
            wait_for(lambda: app.batch_result["counts"]["completed"] == 2, app.batch_refresh)
            assert first_digest in {t["result_sha256"] for t in app.batch_result["tasks"]}
            exported = batch_fixture / "export.json"
            wait_for(exported.is_file, lambda: app.batch_export("spot", exported))
            assert json.loads(exported.read_bytes())["schema"] == "evoquant.vps-spot-reference/3"
            app.tabs.select(app.sim_tab)
            root.update()
            app.chart_mode.set("drawdown")
            app.draw_chart()
            assert app.canvas.find_all()
            app.chart_mode.set("equity")
            app.draw_chart()
            wait_for(lambda: len(app.rolling_table.get_children()) == 2, app.run_rolling)
            wait_for(lambda: len(app.transfer_table.get_children()) == 4, app.run_transfer)
            app.history_table.selection_set(app.history_table.get_children()[0])
            wait_for(lambda: app.backtest["verified"] and "完成" in app.status.get(), app.open_history)
            if args.with_cgk:
                wait_for(lambda: len(app.learning_table.get_children()) > 0, app.run_learning)
                wait_for(lambda: "完成" in app.status.get(), app.run_learning)
                wait_for(lambda: "完成" in app.status.get(), app.import_transfer)
                wait_for(lambda: "完成" in app.status.get(), app.import_transfer)
                assert any(
                    tuple(map(str, app.learning_table.item(i, "values"))) == ("new_training_receipts", "0")
                    for i in app.learning_table.get_children()
                )
            # Real desktop callbacks through the same persistent local journal.
            app.paper_kind.set("paper")
            app.paper_currency.set("USD")
            app.paper_cash.set("1000")
            app.paper_db.set(str(args.workspace / ".self-test-paper.sqlite"))
            wait_for(lambda: app.paper_result and app.paper_result["event_count"] == 0, app.paper_create)
            event_file = args.workspace / ".self-test-paper.jsonl"
            sample = [
                {
                    "id": "submit",
                    "action": "submit",
                    "order_id": "sample",
                    "order": {"symbol": "SYNTH", "side": "buy", "lots": 2, "limit": 400, "fee": 10},
                },
                {"id": "fill", "action": "fill", "order_id": "sample", "price": 390, "cash_delay": 0},
            ]
            with event_file.open("x", encoding="utf-8") as file:
                file.write("\n".join(json.dumps(event) for event in sample))
            app.paper_events.set(str(event_file))
            wait_for(lambda: app.paper_result.get("account", {}).get("event_count") == 2, app.paper_apply)
            assert app.paper_result["account"]["state"]["available_cash"] == 210
            wait_for(lambda: all(r["replayed"] for r in app.paper_result["receipts"]), app.paper_apply)
            wait_for(lambda: app.paper_result.get("event_count") == 2, app.paper_refresh)
            assert app.paper_result["state"]["positions"] == {"SYNTH": 2}

            # A separately imported synthetic historical snapshot drives the actual GUI's causal journal.
            import csv
            import io
            from decimal import Decimal

            from .history import HISTORY_FIELDS, CSVSource, import_history
            from .market import mechanism_fixtures

            profile, raw = mechanism_fixtures(12)["US_EQUITY"]
            history_csv = args.workspace / ".self-test-history.csv"
            with history_csv.open("x", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=HISTORY_FIELDS)
                writer.writeheader()
                for row in csv.DictReader(io.StringIO(raw.decode())):
                    prices = [Decimal(row[k]) for k in ("open", "close")]
                    row.update(high=max(prices), low=min(prices), available_at=row["close_at"])
                    writer.writerow(row)
            folder = import_history(
                CSVSource("synthetic GUI smoke", history_csv),
                profile,
                "2024-01-01T00:00:00Z",
                args.workspace / "history-cache",
            )
            app.hp_folder.set(str(folder))
            app.hp_db.set(str(args.workspace / ".self-test-history-paper.sqlite"))
            app.hp_lookback.set("5")
            app.hp_sessions.set("4")
            wait_for(
                lambda: app.hp_result and app.hp_result["completed_sessions"] == 4,
                lambda: app.run_history_paper(create=True),
            )
            assert app.hp_result["final_metrics"] is None
            app.hp_sessions.set("256")
            wait_for(lambda: app.hp_result["completed_sessions"] == 12, app.run_history_paper)
            assert app.hp_result["reconciled_sessions"] == 12 and app.hp_result["final_metrics"]
            original_head = app.hp_result["ledger"]["head_sha256"]
            wait_for(lambda: app.hp_result["new_sessions"] == 0, lambda: app.run_history_paper(verify=True))
            assert app.hp_result["ledger"]["head_sha256"] == original_head
            # Offline local quote path exercises native data-health rendering, never contacts an exchange in CI.
            qfile = args.workspace / ".self-test-quote.json"
            with qfile.open("x", encoding="utf-8") as file:
                json.dump(
                    {
                        "provider": "local:gui-fixture",
                        "market": "US_EQUITY",
                        "instrument": "SYNTH",
                        "currency": "USD",
                        "source_time_ms": time.time_ns() // 1_000_000,
                        "declared_delay_ms": 900000,
                        "last": "100",
                        "bid": "99.99",
                        "ask": "100.01",
                    },
                    file,
                )
            app.live_db.set(str(args.workspace / ".self-test-quotes.sqlite"))
            app.live_input.set(str(qfile))
            wait_for(lambda: app.live_result and app.live_result["samples"] == 1, app.live_import)
            assert app.live_result["status"] == "delayed" and not app.live_result["fresh_for_display"]
            assert app.live_provider.get() == "local:gui-fixture" and not app.live_auto.get()
            wait_for(lambda: app.live_result["samples"] == 1, app.live_refresh)
            app.tabs.select(app.dashboard_tab)
            app.market_var.set(MARKETS["PORTFOLIO"])
            app.dashboard_market_changed()
            root.update()
            latest = portfolio_snapshot({**app.composed_result, "report": app.composed_result["report"]["portfolio"]})
            assert app.dashboard.snapshots["PORTFOLIO"] == latest
            assert app.dashboard.metric_values[0].get() == f"{latest.equity:,.2f}"
            if args.screenshot:
                # Capture only the test window; never the wider desktop.
                import sys

                from PIL import ImageGrab

                if sys.platform == "win32":
                    import ctypes

                    ImageGrab.grab(window=ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)).save(args.screenshot)
                else:
                    x, y = root.winfo_rootx(), root.winfo_rooty()
                    ImageGrab.grab(bbox=(x, y, x + root.winfo_width(), y + root.winfo_height())).save(args.screenshot)
            if args.receipt:
                args.receipt.write_text(
                    "GUI PASS: preview/backtest/chart/rolling/transfer/replay"
                    + ("/cgk/resume/dedup" if args.with_cgk else "")
                    + "/updates/interactive-chart/paper-journal-replay/history-paper-reconciliation/live-data-health/strategy-expression-replay/parameter-plateau-replay/factor-family-replay/factor-learning-receipts/external-validation-replay/cgk-active-exploration-replay/sealed-candidate-review/portfolio-replay/factor-grammar-mining/composed-first-result/external-commitment-first-result/swap-research-replay/swap-multiwindow/vps-spot-reference/vps-fill-audit/dashboard-native-scroll-market/vps-batch-resume-export\n",
                    encoding="utf-8",
                )
            return 0
        except Exception as exc:  # noqa: BLE001
            import traceback

            if args.receipt:
                args.receipt.write_text(
                    f"GUI FAIL: {type(exc).__name__}: {exc}\n{traceback.format_exc()}", encoding="utf-8"
                )
            return 1
        finally:
            root.destroy()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
