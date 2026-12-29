"""Native, keyboard-accessible navigation and scrollable workspaces."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .dashboard import MARKETS, Snapshot

BG, PANEL, TEXT, MUTED, ACCENT = "#0e141e", "#141e2c", "#edf3ff", "#9aaac0", "#44dfbe"
SIDEBAR, BORDER, SELECTED = "#111923", "#273345", "#163d39"


class ScrollPage(ttk.Frame):
    """The viewport never clips controls: both axes remain accessible."""

    def __init__(self, parent, *, padding=12, min_width=0):
        super().__init__(parent)
        self.min_width = min_width
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, width=1, height=1)
        self.vertical = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.horizontal = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vertical.set, xscrollcommand=self.horizontal.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vertical.grid(row=0, column=1, sticky="ns")
        self.horizontal.grid(row=1, column=0, sticky="ew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.content = ttk.Frame(self.canvas, padding=padding)
        self.window = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.canvas.bind("<Configure>", self.resize)
        self.content.bind("<Configure>", self.resize)
        self._size = None
        self.horizontal_enabled = True

    def resize(self, _event=None):
        # The requested size reflects all controls, including fixed-width tables.
        # The viewport may be smaller (especially at high DPI), so never shrink
        # the content below its natural dimensions.
        width = max(self.canvas.winfo_width(), self.content.winfo_reqwidth(), self.min_width)
        height = max(self.canvas.winfo_height(), self.content.winfo_reqheight())
        if self._size != (width, height):
            self._size = width, height
            self.canvas.itemconfigure(self.window, width=width, height=height)
            self.canvas.configure(scrollregion=(0, 0, width, height))
        if self.horizontal_enabled:
            if width > self.canvas.winfo_width():
                self.horizontal.grid()
            else:
                self.horizontal.grid_remove()


class Navigation(ttk.Frame):
    def __init__(self, parent, sidebar, heading, root):
        super().__init__(parent)
        self.sidebar, self.heading = sidebar, heading
        self.root = root
        self.pages = {}
        self.buttons = {}
        self.current = None
        root.bind_all("<MouseWheel>", self.wheel, add="+")
        root.bind_all("<Button-4>", self.wheel, add="+")
        root.bind_all("<Button-5>", self.wheel, add="+")

    def group(self, title):
        ttk.Label(self.sidebar, text=title, style="NavGroup.TLabel").pack(anchor="w", padx=12, pady=(8, 2))

    def add_page(self, name, label, *, dashboard=False):
        page = ScrollPage(self, padding=11 if dashboard else 14)
        frame = page.content
        button = ttk.Button(self.sidebar, text=label, style="Nav.TButton", command=lambda: self.select(frame))
        button.pack(fill="x", padx=8, pady=1)
        self.pages[str(frame)] = (page, name)
        self.buttons[str(frame)] = button
        return frame

    def select(self, frame=None):
        if frame is None:
            return self.current or ""
        key = str(frame)
        if key not in self.pages:
            raise ValueError("unknown workspace")
        if self.current == key:
            return key
        if self.current is not None:
            self.pages[self.current][0].pack_forget()
            self.buttons[self.current].configure(style="Nav.TButton")
        self.current = key
        page, name = self.pages[key]
        page.pack(fill="both", expand=True)
        page.after_idle(page.resize)
        self.buttons[key].configure(style="NavSelected.TButton")
        self.heading.set(name)
        # A history replay can change pages without clicking the sidebar.
        # Keep the active item visible even on short screens.
        sidebar_page = self.sidebar.master.master
        sidebar_page.after_idle(lambda: self.reveal_button(key, sidebar_page))
        return key

    def reveal_button(self, key, page):
        if self.current != key or not page._size:
            return
        y = self.buttons[key].winfo_y()
        bottom = y + self.buttons[key].winfo_height()
        top = page.canvas.canvasy(0)
        height = page.canvas.winfo_height()
        if y < top:
            page.canvas.yview_moveto(y / page._size[1])
        elif bottom > top + height:
            page.canvas.yview_moveto(max(0, bottom - height) / page._size[1])

    def wheel(self, event):
        # Treeviews, text editors and comboboxes retain their own wheel semantics.
        widget = event.widget
        while isinstance(widget, tk.Misc):
            if isinstance(widget, (ttk.Treeview, tk.Text, ttk.Combobox, ttk.Spinbox)):
                return None
            if isinstance(widget, ScrollPage):
                delta = getattr(event, "delta", 0)
                units = -1 if getattr(event, "num", None) == 4 or delta > 0 else 1
                widget.canvas.yview_scroll(units * 2, "units")
                return "break"
            widget = getattr(widget, "master", None)
        return None


def card(parent, heading):
    frame = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
    tk.Label(frame, text=heading, bg=PANEL, fg=TEXT, font=("Segoe UI", 11, "bold"), anchor="w").pack(fill="x")
    return frame


def label(parent, text="", *, variable=None, color=MUTED, size=9, bold=False, wrap=0):
    return tk.Label(
        parent,
        text=text,
        textvariable=variable,
        bg=PANEL,
        fg=color,
        anchor="w",
        justify="left",
        font=("Segoe UI", size, "bold" if bold else "normal"),
        wraplength=wrap,
    )


class Dashboard:
    """Real report selection, no example balances or assumed active jobs."""

    def __init__(self, parent, select, new_research, demo, open_history, open_cgk, open_paper, open_portfolio):
        self.parent, self.select = parent, select
        self.snapshots: dict[str, Snapshot] = {}
        self.market = "GENERIC"
        self.tasks: list[tuple[str, str]] = []
        self.window = "全部"
        self.source = tk.StringVar(value="尚未加载已复验报告 · 本地离线模拟")
        header = ttk.Frame(parent)
        header.pack(fill="x", pady=(1, 10))
        ttk.Label(header, textvariable=self.source, style="Muted.TLabel", wraplength=335).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(header, text="复验历史记录", command=open_history).pack(side="right", padx=(4, 0))
        ttk.Button(header, text="+ 新建研究", style="Primary.TButton", command=new_research).pack(side="right")
        ttk.Button(header, text="人工演示", command=demo).pack(side="right", padx=4)
        metrics = ttk.Frame(parent)
        metrics.pack(fill="x")
        self.metric_values = []
        self.metric_details = []
        self.metric_boxes = []
        self.big_labels = []
        for i, title in enumerate(("模拟总净值", "持仓市值", "可用现金", "历史最大回撤")):
            metrics.columnconfigure(i, weight=1, uniform="cards")
            box = card(metrics, title)
            box.grid(row=0, column=i, sticky="nsew", padx=(0 if not i else 5, 0), pady=(0, 10))
            value, detail = tk.StringVar(value="—"), tk.StringVar(value="等待复验")
            big = label(box, variable=value, color=TEXT, size=17, bold=True)
            big.pack(fill="x", pady=(7, 3))
            self.metric_boxes.append(box)
            self.big_labels.append(big)
            label(box, variable=detail, wrap=150).pack(fill="x")
            self.metric_values.append(value)
            self.metric_details.append(detail)

        main = ttk.Frame(parent)
        main.pack(fill="x")
        main.columnconfigure(0, weight=7, uniform="main")
        main.columnconfigure(1, weight=4, uniform="main")
        chart = card(main, "历史收益走势 · 已复验模拟")
        chart.grid(row=0, column=0, sticky="nsew", padx=(0, 7), pady=(0, 10))
        controls = tk.Frame(chart, bg=PANEL)
        controls.pack(fill="x", pady=(4, 0))
        for window in ("1 月", "3 月", "6 月", "全部"):
            ttk.Button(controls, text=window, style="Mini.TButton", command=lambda x=window: self.set_window(x)).pack(
                side="right", padx=1
            )
        self.chart = tk.Canvas(chart, bg=PANEL, height=205, width=1, highlightthickness=0)
        self.chart.pack(fill="both", expand=True)
        self.chart.bind("<Configure>", lambda _: self.draw())

        tasks = card(main, "本次会话 · 研究任务")
        tasks.grid(row=0, column=1, sticky="nsew", pady=(0, 10))
        self.task_labels = []
        self.task_widgets = []
        for _ in range(3):
            var = tk.StringVar(value="—")
            task_widget = label(tasks, variable=var, color=TEXT, wrap=245)
            task_widget.pack(fill="x", pady=6)
            self.task_widgets.append(task_widget)
            tk.Frame(tasks, bg=BORDER, height=1).pack(fill="x")
            self.task_labels.append(var)
        ttk.Button(tasks, text="CGK 学习 / 续接 →", style="Mini.TButton", command=open_cgk).pack(
            anchor="w", pady=(5, 0)
        )

        holdings = card(main, "回测末日持仓 · 非实时账户")
        holdings.grid(row=1, column=0, sticky="nsew", padx=(0, 7))
        table_area = tk.Frame(holdings, bg=PANEL)
        table_area.pack(fill="both", expand=True, pady=(6, 3))
        self.holdings = ttk.Treeview(
            table_area, columns=("symbol", "qty", "mark", "value", "weight"), show="headings", height=4
        )
        for key, title, size in (
            ("symbol", "标的", 105),
            ("qty", "数量", 75),
            ("mark", "期末价", 75),
            ("value", "市值", 100),
            ("weight", "占净值", 72),
        ):
            self.holdings.heading(key, text=title)
            self.holdings.column(key, width=size, minwidth=44, anchor="w" if key == "symbol" else "e")
        hs = ttk.Scrollbar(table_area, orient="vertical", command=self.holdings.yview)
        self.holdings.configure(yscrollcommand=hs.set)
        self.holdings.grid(row=0, column=0, sticky="nsew")
        hs.grid(row=0, column=1, sticky="ns")
        table_area.columnconfigure(0, weight=1)
        table_area.rowconfigure(0, weight=1)
        row = tk.Frame(holdings, bg=PANEL)
        row.pack(fill="x")
        ttk.Button(row, text="模拟账户 →", style="Mini.TButton", command=open_paper).pack(side="left")
        ttk.Button(row, text="组合研究 →", style="Mini.TButton", command=open_portfolio).pack(side="left", padx=4)

        risk = card(main, "风险中心 · 同一份报告")
        risk.grid(row=1, column=1, sticky="nsew")
        self.risks = []
        self.risk_widgets = []
        for text in ("总仓位", "单标的集中度", "最大回撤"):
            var = tk.StringVar(value=text + " · —")
            risk_widget = label(risk, variable=var, color=TEXT)
            risk_widget.pack(fill="x", pady=(8, 2))
            self.risk_widgets.append(risk_widget)
            bar = ttk.Progressbar(risk, maximum=100, value=0, style="Risk.Horizontal.TProgressbar")
            bar.pack(fill="x")
            self.risks.append((var, bar, text))
        self.risk_note = tk.StringVar(value="暂无风控证据")
        label(risk, variable=self.risk_note, wrap=245).pack(fill="x", pady=(7, 0))
        self.panels = (chart, tasks, holdings, risk)
        self.compact = None
        parent.master.bind("<Configure>", self.adapt, add="+")
        self.render()

    def adapt(self, _event=None):
        height = self.parent.master.winfo_height()
        if height < 100:
            return
        compact = height < 650
        if compact == self.compact:
            return
        self.compact = compact
        self.chart.configure(height=130 if compact else 240)
        self.holdings.configure(height=2 if compact else 5)
        for box in (*self.metric_boxes, *self.panels):
            box.configure(pady=5 if compact else 10)
        for big in self.big_labels:
            big.configure(font=("Segoe UI", 16 if compact else 19, "bold"))
            big.pack_configure(pady=(4, 1) if compact else (7, 3))
        for widget in self.task_widgets:
            widget.pack_configure(pady=3 if compact else 6)
        for widget in self.risk_widgets:
            widget.pack_configure(pady=(4, 1) if compact else (8, 2))
        self.parent.after_idle(self.parent.master.master.resize)

    def set_market(self, market):
        self.market = market
        self.render()

    def accept(self, snapshot):
        self.snapshots[snapshot.market] = snapshot
        self.select(snapshot.market)
        self.set_market(snapshot.market)

    def task(self, name, state, *, finish=False):
        if finish and self.tasks and self.tasks[0][0] == name:
            self.tasks[0] = (name, state)
        else:
            self.tasks.insert(0, (name, state))
            del self.tasks[3:]
        for index, var in enumerate(self.task_labels):
            var.set(" · ".join(self.tasks[index]) if index < len(self.tasks) else "—")

    def set_window(self, window):
        self.window = window
        self.draw()

    def render(self):
        item = self.snapshots.get(self.market)
        self.holdings.delete(*self.holdings.get_children())
        if not item:
            self.source.set(f"{MARKETS[self.market]} · 尚无本次会话已复验报告")
            for var, detail in zip(self.metric_values, self.metric_details):
                var.set("—")
                detail.set("等待复验")
            for var, bar, title in self.risks:
                var.set(title + " · —")
                bar.configure(value=0)
            self.risk_note.set("运行研究或复验历史记录后显示。")
        else:
            self.source.set(f"{MARKETS[item.market]} · {item.source} · {item.date} · {item.currency} · 已复验模拟")
            for var, value in zip(self.metric_values, (item.equity, item.holdings, item.available)):
                var.set(f"{value:,.2f}")
            self.metric_values[3].set(f"{item.drawdown:.2%}")
            for var, detail in zip(
                self.metric_details,
                (
                    item.currency,
                    f"{item.exposure:.2%} 仓位",
                    f"{item.available / item.equity:.2%} 占净值" if item.equity else "净值为零",
                    "历史峰值至谷值",
                ),
            ):
                var.set(detail)
            for name, qty, mark, value, weight in item.rows:
                self.holdings.insert(
                    "",
                    "end",
                    values=(name, str(qty), "—" if mark is None else str(mark), f"{value:,.2f}", f"{weight:.2%}"),
                )
            for (var, bar, title), (value, limit) in zip(
                self.risks,
                (
                    (item.exposure, item.gross_limit),
                    (item.concentration, item.single_limit),
                    (item.drawdown, item.drawdown_limit),
                ),
            ):
                var.set(f"{title}  {value:.2%}" + (f" / {limit:.2%}" if limit is not None else " / 未单设上限"))
                bar.configure(
                    value=min(100, max(0, float(value) * 100)),
                    style="Breach.Horizontal.TProgressbar"
                    if limit is not None and value > limit
                    else "Risk.Horizontal.TProgressbar",
                )
            breached = item.exposure > item.gross_limit or (
                item.single_limit is not None and item.concentration > item.single_limit
            )
            self.risk_note.set(
                "风控停止已触发"
                if item.stopped
                else "末日标记仓位超限"
                if breached
                else "报告未触发回撤停止；非实时风险保证"
            )
        self.draw()
        self.parent.after_idle(self.parent.master.master.resize)

    def draw(self):
        c = self.chart
        c.delete("all")
        width, height = c.winfo_width(), c.winfo_height()
        if width < 100 or height < 80:
            return
        item = self.snapshots.get(self.market)
        if not item:
            c.create_text(width / 2, height / 2, text="尚无曲线 · 新建研究或复验历史记录", fill=MUTED)
            return
        from datetime import date, timedelta

        end = date.fromisoformat(item.date)
        days = {"1 月": 30, "3 月": 90, "6 月": 180}.get(self.window)
        data = [
            (
                key,
                [
                    (day, float(value))
                    for day, value in series
                    if not days or date.fromisoformat(day) >= end - timedelta(days=days)
                ],
            )
            for key, series in item.series
        ]
        all_values = [value for _, series in data for _, value in series]
        if not all_values:
            return
        lo, hi = min(all_values), max(all_values)
        margin = max((hi - lo) * 0.08, 0.0001)
        lo, hi = lo - margin, hi + margin
        left, right, top, bottom = 9, width - 63, 24, height - 23
        for i in range(5):
            y = top + (bottom - top) * i / 4
            c.create_line(left, y, right, y, fill=BORDER, dash=(3, 5))
            c.create_text(right + 7, y, text=f"{hi - (hi - lo) * i / 4:.1%}", anchor="w", fill=MUTED)
        for i, (key, series) in enumerate(data):
            if not series:
                continue
            color = ACCENT if i == 0 else "#849cff"
            points = [
                coord
                for j, (_, value) in enumerate(series)
                for coord in (
                    left + (right - left) * j / max(1, len(series) - 1),
                    top + (bottom - top) * (hi - value) / (hi - lo),
                )
            ]
            if len(points) >= 4:
                if i == 0:
                    zero = top + (bottom - top) * (hi / (hi - lo))
                    zero = min(bottom, max(top, zero))
                    c.create_polygon(points[0], zero, *points, points[-2], zero, fill="#17323a", outline="")
                c.create_line(*points, fill=color, width=2, dash=() if i == 0 else (4, 4))
            else:
                x, y = points
                c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="")
            c.create_text(
                left + i * 115,
                10,
                text={"trend": "趋势策略", "hold": "目标持有", "base": "组合策略", "equal_hold_benchmark": "等权基准"}[
                    key
                ],
                anchor="w",
                fill=color,
            )
        first = data[0][1][0][0]
        c.create_text(left, bottom + 13, text=first, anchor="w", fill=MUTED)
        c.create_text(right, bottom + 13, text=item.date, anchor="e", fill=MUTED)
