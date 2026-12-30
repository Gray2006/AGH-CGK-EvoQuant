"""Bounded, typed local action registry for the single-window Studio 2 workbench."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import uuid4

from . import __version__, updates
from . import desktop_service as svc
from .engine import Config
from .factor_family import default_catalog

D = Decimal
RUN_PATTERN = re.compile(
    r"(?:backtest|rolling|transfer|strategy|external|sealed-review|portfolio|swap-research|"
    r"swap-window|vps-spot|vps-audit|mining|composed|committed-external|decision)-[a-f0-9]{32}|explore-[a-f0-9]{64}"
)
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"
    default: str = ""
    required: bool = False
    options: tuple[str, ...] = ()
    minimum: int = 0
    maximum: int = 1000000000
    extensions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Action:
    title: str
    tool: str
    detail: str
    fields: tuple[Field, ...]
    advanced: bool = False


def file(key, title, *extensions, required=False):
    return Field(key, title, "file", required=required, extensions=extensions)


def text(key, title, default="", required=True):
    return Field(key, title, "text", default, required)


def integer(key, title, default, low, high):
    return Field(key, title, "int", str(default), True, minimum=low, maximum=high)


def choice(key, title, options, default):
    return Field(key, title, "choice", default, True, tuple(options))


def alias(title="本工作区账本标识"):
    return Field("alias", title, "alias", "default", True)


def runid(key, title, prefixes=()):
    return Field(key, title, "run", required=True, options=tuple(prefixes))


def decimal(key, title, default, required=True):
    return Field(key, title, "decimal", default, required)


SOURCE = (file("csv", "本地行情 CSV（留空＝人工样本）", ".csv"), file("profile", "市场规则 JSON（可选）", ".json"))
CONF = tuple(
    decimal(key, label, getattr(Config(), key))
    for key, label in (
        ("initial_cash", "初始模拟资金"),
        ("fee_fixed", "固定费用"),
        ("fee_bps", "手续费率 bps"),
        ("slippage_bps", "滑点 bps"),
        ("max_allocation", "总仓位上限"),
        ("max_drawdown", "最大回撤上限"),
        ("max_volume_fraction", "模拟成交量上限"),
    )
)
WINDOWS = (
    integer("train", "训练窗口", 100, 2, 2000),
    integer("test", "测试窗口", 60, 2, 2000),
    integer("gap", "隔离窗口", 1, 0, 1000),
)
MANIFEST = file("manifest", "本地清单 JSON（留空＝人工样本）", ".json")
STRATEGY = (
    text("expression", "白名单策略表达式", "close > sma(p_period) and momentum(5) > 0"),
    Field("parameters", "单次参数 JSON", "textarea", '{"p_period":10}', True),
)
GRID = (Field("grid", "参数网格 JSON", "textarea", '{"p_period":[5,10,20]}', True),)
CATALOG = (Field("catalog", "多因子目录 JSON", "textarea", json.dumps(default_catalog(), ensure_ascii=False), True),)
ACTIONS: dict[str, Action] = {}


def add(key, title, tool, detail, fields=(), *, advanced=False):
    ACTIONS[key] = Action(title, tool, detail, tuple(fields), advanced)


add(
    "learn-seconds", "CGK 秒级择时与空仓", "cgk",
    "只学习训练段。隔离 35 秒，比较三档入场压力、四种持有规则和双倍费用。预算为本轮新增组合数。",
    (file("quotes", "秒级回放同格式 CSV", ".csv", required=True),
     integer("train_rows", "训练报价行数", 14000, 100, 249900),
     integer("budget", "本轮预算（0 复查）", 4, 0, 12),
     integer("latency_ms", "模拟延迟（毫秒）", 1000, 1, 5000),
     integer("taker_bps", "单边手续费（基点）", 1, 1, 50)),
    advanced=True,
)

add("seconds", "秒级盘口回放 · 现货", "strategy",
    "只读 BTC-USDT、ETH-USDT 或 AAPL.XNAS 毫秒一档报价。初始 10000 计价币，单次最多 10%，回撤至初始资金的 99% 停机。",
    (file("quotes","单品种一档报价 CSV",".csv",required=True),
     integer("latency_ms","模拟延迟（毫秒）",1000,1,5000),
     integer("taker_bps","单边手续费（基点）",10,0,100)))

add("preview", "预览并校验行情", "data", "读取授权 CSV 与可选市场规则；留空使用真实引擎人工样本。", SOURCE)
add(
    "data-audit",
    "多资产数据质量与来源审查",
    "data",
    "只读核对历史快照、来源声明、日历、时点同步及当前通用组合兼容性；不做回测。可选既有审计报告＝复验。",
    (
        file("audit_manifest", "本地多资产审计清单 JSON", ".json", required=True),
        file("audit_report", "既有审计报告（留空＝新建）", ".json"),
    ),
    advanced=True,
)
add(
    "backtest",
    "运行策略回测并复验",
    "simulation",
    "趋势、持有、现金及成本对照；历史模拟，无实盘。",
    SOURCE + (integer("lookback", "趋势周期", 20, 2, 120),) + CONF,
)
add(
    "export-fills",
    "导出已复验模拟成交",
    "simulation",
    "重新复验指定报告后生成新的本地 CSV，不覆盖原始文件。",
    (runid("run", "已保存回测", ("backtest-",)),),
    advanced=True,
)
add("rolling", "滚动样本外验证", "rolling", "训练/留出窗口分离并独立复验。", SOURCE + WINDOWS)
add("transfer", "跨市场迁移研究", "transfer", "授权市场清单须包含同目录数据；留空运行人工演示。", (MANIFEST,))
add(
    "learn-transfer",
    "CGK 学习跨市场训练证据",
    "transfer",
    "可选本地 CGK 依赖；不学习留出数据，不调用大模型。",
    (runid("run", "已复验跨市场记录", ("transfer-",)),),
    advanced=True,
)
add(
    "learn",
    "CGK 本地研究",
    "cgk",
    "有限预算，训练数据；缺少可选 CGK 时明示失败。",
    (file("csv", "训练行情 CSV（留空＝人工数据）", ".csv"), integer("budget", "本轮预算", 4, 0, 32)),
)
add(
    "cn-daily","A 股盘前 / 盘后出票与盘中预警","strategy",
    "按北京时间自动识别交易阶段。读取本地授权行情目录，仅供研究，不发单。",
    (Field("folder","日历与每日行情目录","folder",required=True),integer("count","候选上限",6,1,20)),
)
add(
    "market-scan",
    "A股全市场 / 板块选股",
    "strategy",
    "读取已授权逐日证券名单与行情，区分触板、封板、盘中及收盘5%；缺失覆盖或验证不足时拒绝概率。",
    (
        file("scan_manifest", "扫描清单 JSON", ".json", required=True),
        file("scan_roster", "逐日市场与板块名单 CSV", ".csv", required=True),
        file("scan_bars", "逐日行情 CSV", ".csv", required=True),
        file("scan_report", "已有报告（留空＝新建）", ".json"),
    ),
)
add(
    "strategy-one",
    "表达式回测并复验",
    "strategy",
    "安全 DSL；禁止任意 Python 代码或未来行情。",
    SOURCE + STRATEGY + CONF,
)
add(
    "strategy-grid",
    "训练选参与双成本样本外",
    "strategy",
    "仅使用训练区选择参数。",
    SOURCE + STRATEGY[:1] + GRID + WINDOWS + CONF,
)
add(
    "strategy-robust",
    "参数平台稳健性",
    "strategy",
    "候选参数、邻域与独立留出复验。",
    SOURCE + STRATEGY[:1] + GRID + WINDOWS + CONF,
    advanced=True,
)
add(
    "strategy-family",
    "多因子策略族研究",
    "strategy",
    "预登记多因子目录与双成本研究。",
    SOURCE + CATALOG + WINDOWS + CONF,
    advanced=True,
)
add(
    "decision-study",
    "交易、空仓与目标持有期限研究",
    "strategy",
    "冻结训练候选、现金/持有/固定趋势及双倍费用对照；不自动晋级、不下单。",
    SOURCE
    + (
        integer("train", "训练窗口", 80, 41, 2000),
        integer("test", "留出窗口", 40, 22, 2000),
        integer("gap", "隔离窗口", 1, 1, 60),
    )
    + CONF,
    advanced=True,
)
add(
    "decision-learn",
    "CGK 交易决策训练回执",
    "strategy",
    "仅接收已复验冻结训练结果；持久恢复、无模型调用，保留失败，不导入留出结果。",
    (runid("run", "已复验决策研究", ("decision-",)), integer("budget", "训练预算", 72, 0, 72)),
    advanced=True,
)
add(
    "learn-family",
    "CGK 学习已复验策略族",
    "strategy",
    "按训练窗检查行情。可疑窗口跳过学习并保留预算。人工诊断分支细化为无成交、风险停、负收益的固定证据，零大模型调用。",
    (
        runid("run", "策略族报告", ("strategy-",)),
        choice("learn_mode", "学习方式", ("原训练回执", "人工数据训练失败诊断"), "原训练回执"),
        integer("budget", "预算", 32, 0, 32),
    ),
    advanced=True,
)
add(
    "explore-family",
    "主动探索训练",
    "cgk",
    "从训练候选中按预算探索，不使用留出收益。",
    SOURCE
    + CATALOG
    + (integer("budget", "本轮预算", 4, 0, 32), choice("seal", "冻结训练候选", ("否", "是"), "否"))
    + CONF,
    advanced=True,
)
add(
    "external",
    "外部统计验证",
    "strategy",
    "本地外部样本清单；先冻结输入后计算。",
    (file("manifest", "外部清单", ".json", required=True),),
    advanced=True,
)
add(
    "exploration-review",
    "冻结候选外部复验",
    "cgk",
    "绑定同一已冻结训练记录。",
    (runid("run", "已冻结训练", ("explore-",)), file("manifest", "外部清单", ".json", required=True)),
    advanced=True,
)
add(
    "external-commit",
    "预登记外部样本",
    "strategy",
    "仅登记，尚不计算首次外部结果；可选绑定冻结训练记录。",
    (
        file("manifest", "外部清单", ".json", required=True),
        Field("training", "冻结训练（可选）", "run", options=("explore-",)),
    ),
    advanced=True,
)
add(
    "external-evaluate",
    "执行首次外部结果 / 复验",
    "strategy",
    "独立冻结的外部承诺；明确此次运行。",
    (runid("run", "已登记外部工作区", ("committed-external-",)),),
    advanced=True,
)
add(
    "portfolio",
    "多资产组合回测",
    "portfolio",
    "同币种共享现金。multifactor_rotation 按动量、回撤和下行风险轮动。留空使用人工组合。",
    (
        MANIFEST,
        choice(
            "allocation_mode",
            "权重模式",
            ("原清单", "fixed", "equal_active", "inverse_volatility", "greedy_min_variance", "multifactor_rotation"),
            "原清单",
        ),
        Field("rebalance_every", "再平衡间隔（可选）", "int", minimum=1, maximum=2000),
        decimal("max_asset_weight", "单资产上限（可选）", "", False),
    ),
)
add(
    "market-basket", "多标的交易与资金调度", "portfolio",
    "A 股、美股、港股、加密现货 · 同币种模拟，使用逐日市场规则。每个交易日每只标的只允许一个方向，卖款按规则解冻。",
    (file("basket","市场组合清单 JSON（留空＝人工 A 股样本）",".json"),
     decimal("initial","初始资金","100000"),integer("max_names","持仓数量上限",6,1,64),
     choice("profile","调度档案",("自适应","保守","均衡","进取"),"自适应"),
     decimal("single_pct","单标的上限 %","20"),decimal("reserve_pct","预留资金 %","20")),
)
add(
    "managed",
    "组合模拟托管",
    "portfolio",
    "每个账本绑定资金、策略和风险设置。切换档位请换账本标识。上限填小数，只能收紧。留空清单使用人工样本。",
    (MANIFEST,alias(),choice("tier","风险档位",("防御","保守","均衡","积极","激进","动态","动态择时"),"均衡"),
     integer("sessions","推进天数（0 复验）",60,0,256),
     decimal("gross_limit","总仓上限","",False),decimal("single_limit","单标的上限","",False),
     decimal("stop_limit","回撤停机线","",False),
     Field("interval","调仓间隔（天）","int",minimum=1,maximum=60)),
)
add(
    "portfolio-study",
    "组合训练优化与样本外",
    "portfolio",
    "选择 multifactor_rotation 加入多因子轮动与同期投票对照。自定义研究以 JSON 为准。",
    (MANIFEST, file("study", "配置研究 JSON（可选）", ".json")) + ACTIONS["portfolio"].fields[1:],
    advanced=True,
)
add(
    "mining",
    "自动挖掘策略结构",
    "portfolio",
    "仅训练数据。",
    SOURCE + (file("catalog", "策略结构目录 JSON（可选）", ".json"),) + CONF,
    advanced=True,
)
add(
    "compose",
    "冻结挖掘→组合计划",
    "portfolio",
    "生成锁定约束，留空使用人工计划。",
    (file("plan", "组合计划 JSON（可选）", ".json"),),
    advanced=True,
)
add(
    "compose-evaluate",
    "冻结组合首次评估",
    "portfolio",
    "明确运行已冻结组合。",
    (runid("run", "冻结组合记录", ("composed-",)),),
    advanced=True,
)
add("swap", "离线合约研究", "swap", "线性 USDT 仅模拟，留空运行人工样本。", (MANIFEST,))
add(
    "swap-window",
    "合约多时段固定留出",
    "swap",
    "数据清单与固定分窗计划须配套。",
    (MANIFEST, file("plan", "固定分窗计划 JSON（可选）", ".json")),
    advanced=True,
)
add(
    "swap-learn",
    "CGK 训练回执学习",
    "swap",
    "只接受已复验单一留出研究的训练回执。",
    (runid("run", "合约研究", ("swap-research-",)), integer("budget", "预算", 3, 0, 32)),
    advanced=True,
)
add(
    "vps-brief",
    "多维评估",
    "vps",
    "汇总财务、新闻与政策证据。模拟和学习需附带行情，填 0 可关闭。连续模式仅接受追加行情。",
    (
        choice("feed_mode", "数据来源", ("人工演示", "本地快照", "VPS 在线拉取"), "人工演示"),
        text("target","在线锁定市场/代码",required=False),
        file("brief", "本地快照 JSON", ".json"),
        choice("paper_mode","模拟账本",("冻结快照","连续追加"),"冻结快照"),
        integer("sessions", "模拟推进天数", 0, 0, 256),
        integer("budget", "CGK 新回执上限", 0, 0, 32),
        choice("paper_strategy","模拟策略",("原趋势","低换手趋势"),"原趋势"),
        choice("generation","探索模式",("预设策略族","挖掘因子并迭代"),"预设策略族"),
        integer("probes", "主动探索次数", 0, 0, 16),
    ),
)
add(
    "vps-spot",
    "VPS 多时段现货验证",
    "vps",
    "严格流动性及基准判定；留空＝人工演示。",
    (
        file("history", "历史数据 JSON", ".json"),
        file("plan", "固定分窗计划 JSON", ".json"),
        file("receipt", "来源回执 JSON（可选，引用同目录数据）", ".json"),
    ),
)
add(
    "vps-audit",
    "VPS 成交归因",
    "vps",
    "本地成交、合约与来源文件；不访问账户。",
    (
        file("fills", "成交 JSON", ".json"),
        file("contracts", "合约 JSON", ".json"),
        file("provenance", "来源 JSON（可选）", ".json"),
        decimal("initial_equity", "初始权益（可选）", "", False),
    ),
)
add(
    "vps-reconcile",
    "账户权益与资金流对账",
    "vps",
    "仅限显式选择的本地单 USDT 线性账户清单及其目录内授权导出文件。复验不等于外部真实性认证，无账户连接。",
    (
        file("account_manifest", "本地账户资料清单 JSON", ".json", required=True),
        file("account_report", "既有对账报告（留空＝新建）", ".json"),
    ),
    advanced=True,
)
add(
    "batch-create",
    "冻结新本地批次",
    "batch",
    "输入清单引用其目录内授权文件；新数据库不覆盖。",
    (alias("批处理标识"), file("manifest", "批处理清单 JSON", ".json", required=True)),
)
add(
    "batch-run",
    "运行 / 续接本地批次",
    "batch",
    "每轮有界；已完成任务不重算。",
    (alias("批处理标识"), integer("max_tasks", "最多任务", 1, 1, 16)),
)
add("batch-status", "检查持久任务", "batch", "只读核对任务状态和摘要。", (alias("批处理标识"),))
add(
    "batch-export",
    "导出已完成的任务",
    "batch",
    "生成新的本地 JSON；不覆盖原始报告。",
    (alias("批处理标识"), text("task", "已完成任务 ID")),
    advanced=True,
)
add(
    "paper-create",
    "新建持久模拟账户",
    "paper",
    "完全本地的独立 SQLite 模拟账本，不是真实资金。",
    (
        alias(),
        choice("kind", "账本模式", ("paper", "a_share"), "paper"),
        text("currency", "币种", "CNY"),
        integer("cash", "初始现金（最小货币单位）", 1000000, 1, 10**12),
    ),
)
add("paper-status", "回放并核验模拟账本", "paper", "重建本地纸面状态。", (alias(),))
add(
    "paper-events",
    "导入本地模拟事件",
    "paper",
    "仅模拟事件 JSONL，原子写入 Studio2 本地账本。",
    (alias(), file("events", "模拟事件 JSONL", ".jsonl", required=True)),
    advanced=True,
)
HP = (
    alias(),
    Field("folder", "历史行情快照目录", "folder", required=True),
    file("calendar", "交易日历 CSV（可选）", ".csv"),
    choice("strategy", "策略", ("trend", "buffered", "hold", "cash"), "trend"),
    integer("lookback", "周期", 20, 2, 120),
    decimal("cash", "初始模拟资金", "10000"),
)
add(
    "history-create",
    "历史行情模拟：创建并启动",
    "history-paper",
    "冻结历史输入，模拟会话逐步对账。",
    HP + (integer("sessions", "每轮会话数", 64, 1, 2000),),
)
add(
    "history-resume",
    "继续历史模拟",
    "history-paper",
    "相同数据、相同绑定账本续跑。",
    HP + (integer("sessions", "每轮会话数", 64, 1, 2000),),
)
add("history-verify", "只读复验历史模拟", "history-paper", "不追加会话。", HP, advanced=True)
add(
    "quote-import",
    "导入授权本地报价",
    "live",
    "导入授权本地文件；公开行情获取需另行显式选择。",
    (alias("报价缓存标识"), file("source", "本地报价 JSON", ".json", required=True)),
)
add(
    "quote-status",
    "查看本地行情健康",
    "live",
    "仅查看缓存及实际时间戳，不调用在线 API。",
    (
        alias("报价缓存标识"),
        text("provider", "来源", "okx"),
        text("market", "市场", "CRYPTO_SPOT"),
        text("instrument", "标的", "BTC-USDT"),
    ),
)
add(
    "replay",
    "历史报告独立复验",
    "history",
    "按明确记录调用对应验证器，所有结果为本地研究。",
    (runid("run", "工作区报告"),),
)

add(
    "quote-poll",
    "获取 OKX 公开现货快照（联网）",
    "live",
    "仅固定公开接口、一次请求、无账户凭据、返回源时点及健康状态。可在行情页显式开启低频自动刷新；不会学习或上传报价。",
    (alias("报价缓存标识"), text("instrument", "现货标的", "BTC-USDT")),
    advanced=True,
)
add("update-check", "检查正式版本（联网）", "settings", "仅查询固定 GitHub 公开发行元数据，无下载和自动安装。")
add(
    "update-config",
    "设置启动自动检查更新",
    "settings",
    "默认关闭。启用后只在启动时按既有每日限频查询固定发行接口。",
    (choice("automatic", "启用启动自动检查", ("关闭", "开启"), "关闭"),),
)


class LocalTools:
    """No user-supplied command names, unscoped paths, or writable source tokens."""

    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()
        self._daily_cache = {}
        self._selected = OrderedDict()
        self._guard = threading.Lock()

    def specs(self):
        return {key: asdict(value) for key, value in ACTIONS.items()}

    def _field(self, action, field):
        if not isinstance(action, str) or action not in ACTIONS or not isinstance(field, str):
            raise ValueError("未知操作")
        f = next((f for f in ACTIONS[action].fields if f.key == field), None)
        if f is None:
            raise ValueError("未知字段")
        return f

    def _register_selection(self, action, key, selected):
        f = self._field(action, key)
        if f.kind not in {"file", "folder"}:
            raise ValueError("此字段不接受文件")
        p = Path(selected)
        if p.is_symlink() or p.resolve() != p.absolute():
            raise ValueError("不接受符号链接或跨目录重定向")
        if f.kind == "file" and (
            not p.is_file()
            or p.suffix.lower() not in f.extensions
            or p.stat().st_size
            > ((160 if action == "market-scan" and key in {"scan_bars", "scan_roster"} else 64) * 1024**2)
        ):
            raise ValueError("文件类型或大小不符合约束")
        if f.kind == "folder" and not p.is_dir():
            raise ValueError("请选择实际目录")
        p = p.resolve()
        st = p.stat()
        token = uuid4().hex
        with self._guard:
            self._selected[token] = (action, key, p, st.st_size, st.st_mtime_ns, st.st_ino)
            while len(self._selected) > 256:
                self._selected.popitem(last=False)
        return {"ok": True, "token": token, "name": p.name}

    def choose(self, window, action, key):
        f = self._field(action, key)
        if f.kind not in {"file", "folder"}:
            raise ValueError("此字段不需要本地文件选择")
        if window is None:
            raise ValueError("仅实际本地 Studio 窗口可选文件")
        import webview

        if f.kind == "folder":
            choices = window.create_file_dialog(webview.FileDialog.FOLDER)
        else:
            pattern = ";".join("*" + x for x in f.extensions)
            choices = window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False, file_types=(f"授权本地数据 ({pattern})",)
            )
        if not choices:
            return {"ok": False, "cancelled": True}
        return self._register_selection(action, key, choices[0])

    def _run_path(self, name, prefixes=()):
        if not isinstance(name, str) or not RUN_PATTERN.fullmatch(name) or (prefixes and not name.startswith(prefixes)):
            raise ValueError("请选择本工作区内的明确报告")
        path = self.workspace / name
        if not path.is_dir() or path.is_symlink() or path.resolve().parent != self.workspace:
            raise ValueError("报告目录无效")
        return path

    def runs(self):
        result = []
        for p in self.workspace.iterdir():
            if (
                RUN_PATTERN.fullmatch(p.name)
                and not p.is_symlink()
                and p.is_dir()
                and p.resolve().parent == self.workspace
            ):
                result.append(p.name)
        return sorted(result, reverse=True)[:300]

    def _parse(self, action, values):
        if not isinstance(action, str) or action not in ACTIONS or type(values) is not dict:
            raise ValueError("未知操作或表单")
        fields = ACTIONS[action].fields
        if set(values) - {f.key for f in fields}:
            raise ValueError("表单包含未知字段")
        parsed = {}
        for f in fields:
            v = values.get(f.key, f.default)
            if type(v) is not str or len(v) > (16384 if f.kind == "textarea" else 512):
                raise ValueError(f"{f.label} 类型或长度无效")
            if not v.strip():
                if f.required:
                    raise ValueError(f"必须提供：{f.label}")
                parsed[f.key] = None
                continue
            if f.kind in {"file", "folder"}:
                with self._guard:
                    selection = self._selected.get(v)
                # Same role only: a previously selected CSV/profile may be explicitly
                # reused by the user in a different form. No other token cross-binding.
                if not selection or (
                    selection[:2] != (action, f.key) and not (f.key in {"csv", "profile"} and selection[1] == f.key)
                ):
                    raise ValueError("必须由对应字段的本地选择器授权文件")
                p = selection[2]
                if p.is_symlink() or p.resolve() != p.absolute():
                    raise ValueError("已选择输入路径发生转移")
                st = p.stat()
                if action=="cn-daily" and f.kind=="folder":
                    if not p.is_dir() or st.st_ino!=selection[5]:
                        raise ValueError("行情目录已替换")
                elif (st.st_size, st.st_mtime_ns, st.st_ino) != selection[3:]:
                    raise ValueError("已选择输入发生变化；请重新选择")
                parsed[f.key] = p
            elif f.kind == "run":
                parsed[f.key] = self._run_path(v, f.options)
            elif f.kind == "int":
                if not re.fullmatch(r"[0-9]{1,14}", v) or not f.minimum <= int(v) <= f.maximum:
                    raise ValueError(f"{f.label} 超出范围")
                parsed[f.key] = int(v)
            elif f.kind == "decimal":
                if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,12})?", v) or not D(v).is_finite() or D(v) > D("1e14"):
                    raise ValueError(f"{f.label} 必须是有限非负十进制")
                parsed[f.key] = v
            elif f.kind == "choice":
                if v not in f.options:
                    raise ValueError(f"{f.label} 选项无效")
                parsed[f.key] = v
            elif f.kind == "alias":
                if not ALIAS.fullmatch(v):
                    raise ValueError("账本标识只允许 1–32 个 ASCII 字母、数字、下划线和短划线")
                parsed[f.key] = v
            else:
                parsed[f.key] = v
        return parsed

    def _owned_path(self, family, name, suffix=".sqlite"):
        folder = self.workspace / "studio2-managed"
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or folder.resolve().parent != self.workspace:
            raise ValueError("Studio2 管理目录重定向")
        path = folder / f"{family}-{name}{suffix}"
        if path.is_symlink() or path.resolve().parent != folder.resolve():
            raise ValueError("Studio2 管理文件重定向")
        return path

    def _update_path(self):
        return self._owned_path("updates", "settings", ".json")

    def _read_updates(self):
        path = self._update_path()
        return updates.load_settings(path) if path.exists() else updates.UpdateSettings(automatic=False)

    def update_status(self):
        settings = self._read_updates()
        cached = settings.prior_notice(__version__)
        return {
            "automatic": settings.automatic,
            "last_attempt": settings.last_attempt,
            "cached": asdict(cached) if cached else None,
        }

    def check_update(self, *, automatic=False):
        settings = self._read_updates()
        if automatic and not settings.due():
            return {"status": "skipped", **self.update_status()}
        # Save attempted time first so network failures cannot cause repeated startup checks.
        updates.save_settings(self._update_path(), replace(settings, last_attempt=int(time.time())))
        result = updates.fetch_update(__version__)
        if result.state != "unavailable":
            current = self._read_updates()
            updates.save_settings(
                self._update_path(), replace(current, latest_tag=result.latest, desktop_asset=result.desktop_asset)
            )
        return {
            "status": result.state,
            "current": __version__,
            "latest": result.latest,
            "desktop_asset": result.desktop_asset,
            "official_release": result.url,
            "automatic": settings.automatic,
            "automatic_requested": automatic,
            "automatic_installation": False,
        }

    def execute(self, action, values):
        a = self._parse(action, values)
        w = self.workspace
        csv, profile = a.get("csv"), a.get("profile")
        config = Config(**{k: a[k] for k in Config.__dataclass_fields__ if k in a})
        if action == "learn-seconds":
            from .report import encoded
            from .seconds_learning import learn

            report = learn(a.pop("quotes").read_bytes(), self._owned_path("learning","seconds"), **a)
            target = self._owned_path("seconds-study", uuid4().hex, ".json")
            with target.open("xb") as stream:
                stream.write(encoded(report))
            return {"path": target, "report": report}
        if action == "seconds":
            from .report import encoded
            from .seconds import replay

            report = replay(a["quotes"].read_bytes(), a["latency_ms"], a["taker_bps"])
            target = self._owned_path("seconds",uuid4().hex,".json")
            with target.open("xb") as stream:
                stream.write(encoded(report))
            return {"path":target,"report":report}
        if action == "preview":
            return svc.preview(csv, profile)
        if action == "cn-daily":
            from .cn_daily import run
            from .report import digest

            folder = self._owned_path("cn-daily", digest(str(a["folder"]).encode())[:20], "")
            result = run(a["folder"], count=a["count"], cache=self._daily_cache, tracking=folder)
            if result.get("tracking"):
                result = {**result, "tracking": {**result["tracking"], "today": result["tracking"]["today"][:12]}}
            return result
        if action == "market-scan":
            from .market_scan import TARGETS, scan_files
            from .report import encoded

            report = scan_files(a["scan_manifest"], a["scan_roster"], a["scan_bars"])
            payload = encoded(report)
            existing = a["scan_report"]
            target = existing or self._owned_path("market-scan", uuid4().hex, ".json")
            if existing is not None:
                if existing.read_bytes() != payload:
                    raise ValueError("市场扫描报告复验不一致")
            else:
                with target.open("xb") as f:
                    f.write(payload)
            top = {k: report["rankings"][k][:5] for k in TARGETS}
            symbols = {r["symbol"] for group in top.values() for r in group}
            # Full market result remains on disk; do not send thousands of rows to WebView.
            summary = {
                "schema": report["schema"],
                "session": report["session"],
                "scope": report["scope"],
                "coverage_status": report["coverage_status"],
                "coverage": report["coverage"][report["session"]],
                "rankings": top,
                "features": {s: report["features"][s] for s in sorted(symbols)},
                "models": {k: report["models"][k]["status"] for k in TARGETS},
                "warning": report["warning"],
            }
            return {
                "path": target,
                "verified": existing is not None,
                "ranked_count": len(report["features"]),
                "coverage_status": report["coverage_status"],
                "report": summary,
            }
        if action == "data-audit":
            from .data_quality import run

            source, prior = a["audit_manifest"], a.get("audit_report")
            target = prior or self._owned_path("quality", uuid4().hex, ".json")
            if prior is None:
                run(source, target)
            run(source, target, verify=True)
            report = svc.read_json(target)
            return {
                "path": target,
                "verified": True,
                "status": report["status"],
                "eligible_for_generic_portfolio": report["eligible_for_generic_portfolio"],
                "local_integrity_and_alignment_pass": report["local_integrity_and_alignment_pass"],
                "审计结论": "满足声明的通用离线模拟口径"
                if report["eligible_for_generic_portfolio"]
                else "存在数据或规则阻碍，不可进入通用组合",
                "report": report,
            }
        if action == "backtest":
            return svc.backtest(w, csv, profile, config, a["lookback"])
        if action == "export-fills":
            out = self._owned_path("fills", uuid4().hex, ".csv")
            return {"path": out, "count": svc.export_fills(a["run"], out), "verified": True}
        if action == "rolling":
            return svc.rolling(w, csv, profile, a["train"], a["test"], a["gap"])
        if action == "transfer":
            return svc.transfer(w, a["manifest"])
        if action == "learn-transfer":
            record = svc.reopen_transfer(a["run"])
            return svc.learn_transfer(w, record["manifest"], a["run"] / "report.json")
        if action == "learn":
            return svc.learn(w, csv, a["budget"])
        if action in {"strategy-one", "strategy-grid", "strategy-robust", "strategy-family"}:
            return svc.strategy_experiment(
                w,
                csv,
                profile,
                a.get("expression", ""),
                a.get("parameters", a.get("grid", "{}")),
                config,
                study=action != "strategy-one",
                robust=action in {"strategy-robust", "strategy-family"},
                family_catalog_json=a.get("catalog"),
                train=a.get("train", 100),
                test=a.get("test", 60),
                gap=a.get("gap", 1),
            )
        if action == "decision-study":
            return svc.decision_experiment(w, csv, profile, config, train=a["train"], test=a["test"], gap=a["gap"])
        if action == "decision-learn":
            return svc.learn_decision(w, a["run"], a["budget"])
        if action == "learn-family":
            if a["learn_mode"] == "原训练回执":
                return svc.learn_family(w, a["run"], a["budget"])
            from .data import synthetic
            from .factor_gate_diagnostics import diagnose_family_training
            from .strategy_research import REPORT_LIMIT, read_object

            # Distinct bounded journal; never open a real-data report or legacy training database.
            path = a["run"]
            report = read_object(path / "report.json", REPORT_LIMIT)
            if report.get("source") != "synthetic" or read_object(path / "spec.json") != report.get("catalog"):
                raise ValueError("训练失败诊断只接受冻结的人工数据策略族；请明确选择人工数据研究")
            db = self._owned_path("factor-gate", "diagnostics")
            result = diagnose_family_training(synthetic(), report, db, budget=a["budget"])
            return {
                "path": db,
                "verified": True,
                "训练诊断结论": "仅人工训练门限的固定观察；回执完成不代表自主学习效果或真实市场收益",
                **{
                    key: result[key]
                    for key in (
                        "new_gate_receipts",
                        "remaining_budget",
                        "complete",
                        "model_calls",
                        "heldout_results_ingested",
                        "generalization_verified",
                    )
                },
                "report": result,
            }
        if action == "explore-family":
            return svc.explore_family(
                w,
                csv,
                profile,
                a["catalog"],
                config,
                budget=0 if a["seal"] == "是" else a["budget"],
                seal=a["seal"] == "是",
            )
        if action == "external":
            return svc.external_experiment(w, a["manifest"])
        if action == "exploration-review":
            return svc.exploration_review(w, a["run"], a["manifest"])
        if action == "external-commit":
            return svc.commit_external_experiment(w, a["manifest"], training=a["training"])
        if action == "external-evaluate":
            return svc.reopen_committed_external(a["run"], evaluate=True)
        if action=="market-basket":
            from .market_basket import demo_cn, load_basket, simulate

            a["profile"]={"自适应":"adaptive","保守":"conservative","均衡":"balanced","进取":"growth"}[a["profile"]]
            path=a.pop("basket")
            r=simulate(load_basket(path) if path else demo_cn(),**a)
            r["synthetic"]=not path
            r["last"]=r.pop("curve")[-1]
            r["fill_count"]=len(r["fills"])
            r["fills"]=r["fills"][-25:]
            return r
        if action=="managed":
            from tempfile import TemporaryDirectory

            from .managed import advance
            from .portfolio import write_demo

            with TemporaryDirectory() as tmp:
                manifest=a.pop("manifest") or write_demo(Path(tmp)/"demo")
                db=self._owned_path("managed",a.pop("alias"))
                return advance(manifest,db,**a)
        if action in {"portfolio", "portfolio-study"}:
            overrides = {} if a["allocation_mode"] == "原清单" else {"allocation_mode": a["allocation_mode"]}
            for name in ("rebalance_every", "max_asset_weight"):
                if a[name] is not None:
                    overrides[name] = a[name]
            return svc.portfolio_experiment(
                w, a["manifest"], study=action == "portfolio-study", study_path=a.get("study"), overrides=overrides
            )
        if action == "mining":
            return svc.mining_experiment(w, csv, profile, a["catalog"], config)
        if action == "compose":
            return svc.compose_portfolio_experiment(w, a["plan"])
        if action == "compose-evaluate":
            return svc.run_composed_portfolio(a["run"])
        if action == "swap":
            return svc.swap_experiment(w, a["manifest"])
        if action == "swap-window":
            return svc.swap_window_experiment(w, a["manifest"], a["plan"])
        if action == "swap-learn":
            svc.reopen_swap(a["run"])
            return svc.swap_learning(a["run"], self._owned_path("swap-training", a["run"].name), budget=a["budget"])
        if action == "vps-brief":
            from .vps_feed import demo, fetch, process, read_file

            mode = a["feed_mode"]
            if bool(a["brief"]) != (mode == "本地快照"):
                raise ValueError("请选择本地快照并指定文件，或清空文件后切换来源")
            raw = read_file(a["brief"]) if a["brief"] else fetch() if mode == "VPS 在线拉取" else demo()
            result = process(
                raw, self._owned_path("feed", "cache", ""), sessions=a["sessions"], budget=a["budget"], probes=a["probes"],
                evolve=a["generation"]=="挖掘因子并迭代",
                paper_strategy="buffered" if a["paper_strategy"]=="低换手趋势" else "trend",
                continuous=a["paper_mode"] == "连续追加", online=mode == "VPS 在线拉取",target=a["target"],
            )
            return {"report": result, "feed_mode": mode}
        if action == "vps-spot":
            return svc.vps_spot_experiment(w, a["history"], a["plan"], a["receipt"])
        if action == "vps-audit":
            return svc.vps_audit_experiment(w, a["fills"], a["contracts"], a["provenance"], a["initial_equity"] or "")
        if action == "vps-reconcile":
            from .account_reconcile import run

            source, prior = a["account_manifest"], a.get("account_report")
            target = prior or self._owned_path("reconcile", uuid4().hex, ".json")
            if prior is None:
                run(source, target)
            run(source, target, verify=True)
            report = svc.read_json(target)
            conclusion = {
                "locally_reconciled": "本地声明的金额已对平；并未认证外部真实性",
                "unexplained_difference": "声明证据完整但存在未解释差额或仓位差异",
                "insufficient_evidence": "仅计算已知分量；证据不足，不可认定完成对账",
            }
            return {
                "path": target,
                "verified": True,
                "status": report["status"],
                "对账结论": conclusion[report["status"]],
                "all_monetary_evidence_declared_complete": report["all_monetary_evidence_declared_complete"],
                "full_review_evidence_declared_complete": report["full_review_evidence_declared_complete"],
                "report": report,
            }
        if action.startswith("batch-"):
            db = self._owned_path("batch", a["alias"])
            if action == "batch-create":
                return svc.invoke("vps-batch-create", "--manifest", a["manifest"], "--db", db)
            if action == "batch-run":
                return svc.invoke("vps-batch-run", "--db", db, "--max-tasks", a["max_tasks"])
            if action == "batch-status":
                return svc.invoke("vps-batch-status", "--db", db)
            out = self._owned_path("batch-export", uuid4().hex, ".json")
            result = svc.invoke("vps-batch-export", "--db", db, "--task", a["task"], "--out", out)
            return {"path": out, "receipt": result}
        if action.startswith("paper-"):
            db = self._owned_path("paper", a["alias"])
            if action == "paper-create":
                return svc.invoke(
                    "paper-init", "--db", db, "--kind", a["kind"], "--currency", a["currency"], "--cash", a["cash"]
                )
            if action == "paper-status":
                return svc.invoke("paper-status", "--db", db)
            return svc.invoke("paper-apply", "--db", db, "--events", a["events"])
        if action in {"history-create", "history-resume", "history-verify"}:
            db = self._owned_path("history", a["alias"])
            args = [
                "paper-history",
                "--folder",
                a["folder"],
                "--db",
                db,
                "--strategy",
                a["strategy"],
                "--lookback",
                a["lookback"],
                "--initial-cash",
                a["cash"],
                "--max-sessions",
                a.get("sessions", 0),
            ]
            if a["calendar"]:
                args.extend(["--calendar", a["calendar"]])
            if action == "history-create":
                args.append("--create")
            return svc.invoke(*args)
        if action == "update-check":
            return self.check_update()
        if action == "update-config":
            settings = self._read_updates()
            updates.save_settings(self._update_path(), replace(settings, automatic=a["automatic"] == "开启"))
            return self.update_status()
        if action == "quote-poll":
            if not re.fullmatch(r"[A-Z0-9]{1,16}-[A-Z0-9]{1,16}", a["instrument"]):
                raise ValueError("OKX 公开现货标识必须是 BASE-QUOTE")
            return svc.invoke(
                "live-poll",
                "--db",
                self._owned_path("quotes", a["alias"]),
                "--instrument",
                a["instrument"],
                "--create",
                "--count",
                1,
                accepted_statuses=(0, 3),
            )
        if action == "quote-import":
            return svc.invoke(
                "live-import",
                "--db",
                self._owned_path("quotes", a["alias"]),
                "--input",
                a["source"],
                "--create",
                accepted_statuses=(0, 3),
            )
        if action == "quote-status":
            return svc.invoke(
                "live-status",
                "--db",
                self._owned_path("quotes", a["alias"]),
                "--provider",
                a["provider"],
                "--market",
                a["market"],
                "--instrument",
                a["instrument"],
            )
        if action == "replay":
            path = a["run"]
            dispatch = (
                ("committed-external-", svc.reopen_committed_external),
                ("sealed-review-", svc.reopen_exploration_review),
                ("swap-window-", svc.reopen_swap_window),
                ("swap-research-", svc.reopen_swap),
                ("vps-spot-", svc.reopen_vps_spot),
                ("vps-audit-", svc.reopen_vps_audit),
                ("backtest-", svc.reopen),
                ("rolling-", svc.reopen_rolling),
                ("transfer-", svc.reopen_transfer),
                ("strategy-", svc.reopen_strategy),
                ("decision-", svc.reopen_decision),
                ("portfolio-", svc.reopen_portfolio),
                ("external-", svc.reopen_external),
                ("explore-", svc.reopen_exploration),
                ("mining-", svc.reopen_mining),
                ("composed-", svc.reopen_composed_portfolio),
            )
            for prefix, fn in dispatch:
                if path.name.startswith(prefix):
                    return fn(path)
        raise ValueError("操作未实现")


def verified_curve_series(value):
    """Bounded, exact observation samples from *verified* simulation reports only."""
    if not isinstance(value, dict) or value.get("verified") is not True:
        return []
    report = value.get("report", value)
    if not isinstance(report, dict):
        return []
    results = report.get("results", {})
    candidates = list(results.items())[:8] if isinstance(results, dict) else []
    if isinstance(report.get("result"), dict):
        candidates = [("候选策略", report["result"])] + candidates[:7]
    series = []
    for name, result in candidates:
        curve = result.get("curve") if isinstance(result, dict) else None
        if not isinstance(curve, list) or not curve:
            continue
        rows = []
        # Never invent missing timestamps or equity; unknown contracts have no chart.
        minor = all(isinstance(row, dict) and "equity_minor" in row for row in curve)
        key = "equity_minor" if minor else "equity"
        for row in curve:
            if not isinstance(row, dict):
                break
            at = row.get("date", row.get("at"))
            amount = row.get(key)
            if not isinstance(at, str) or not 1 <= len(at) <= 64 or amount is None:
                break
            try:
                raw = str(amount)
                if len(raw) > 80:
                    break
                equity = D(raw)
                if not equity.is_finite() or abs(equity.as_tuple().exponent) > 100:
                    break
                if minor:
                    with localcontext() as context:
                        context.prec = 100
                        equity = equity / 100
            except ArithmeticError:
                break
            if equity.copy_abs() > D("1e30"):
                break
            rows.append((at, equity))
        if len(rows) != len(curve):
            continue
        low = min(x[1] for x in rows)
        high = max(x[1] for x in rows)
        # Keep endpoints and the observed low/high in every bucket; not an interpolation.
        if len(rows) <= 240:
            indices = list(range(len(rows)))
        else:
            width = (len(rows) + 117) // 118
            keep = {0, len(rows) - 1}
            for start in range(0, len(rows), width):
                bucket = range(start, min(start + width, len(rows)))
                keep.add(min(bucket, key=lambda i: rows[i][1]))
                keep.add(max(bucket, key=lambda i: rows[i][1]))
            indices = sorted(keep)
        with localcontext() as context:
            context.prec = 160
            points = [
                {
                    "index": i,
                    "at": rows[i][0],
                    "equity": format(rows[i][1], "f"),
                    "x": i * 1000 // max(1, len(rows) - 1),
                    "y": int((rows[i][1] - low) * 1000 / (high - low)) if high != low else 500,
                }
                for i in indices
            ]
        series.append(
            {
                "name": str(name)[:80],
                "total": len(rows),
                "points": points,
                "unit": "报告金额单位（分转主单位）" if minor else "报告金额单位",
                "low": format(low, "f"),
                "high": format(high, "f"),
            }
        )
    return series


def _quality_summary(q):
    reasons = {
        "missing_daily_bar": "加密日线断档",
        "repeated_quotes": "连续重复行情",
        "overnight_discontinuity": "隔夜价格跳变",
        "intraday_discontinuity": "日内价格跳变",
        "no_tradable_sessions": "无可交易日",
    }
    return "、".join(f"{reasons.get(k, k)} {day}" for k, day in q["issues"].items())


def visible_result(value):
    """Bound DOM payload; all omitted values remain in existing engine artifacts."""
    truncated = False
    remaining = 1200

    def project(x, depth=0):
        nonlocal truncated, remaining
        remaining -= 1
        if remaining < 0:
            truncated = True
            return "…（显示上限）"
        if isinstance(x, Path):
            return x.name
        if isinstance(x, Decimal):
            return str(x)
        if depth > 7:
            truncated = True
            return "…（详细内容见原始记录）"
        if isinstance(x, dict):
            if len(x) > 40:
                truncated = True
            return {str(k): project(v, depth + 1) for k, v in list(x.items())[:40]}
        if isinstance(x, (list, tuple)):
            if len(x) > 100:
                truncated = True
            return [project(v, depth + 1) for v in x[:100]]
        if isinstance(x, str) and len(x) > 600:
            truncated = True
            return x[:600] + "…"
        return x

    # Surface actual metrics in a concise table; no synthetic outcomes.
    data = value.get("report", value) if isinstance(value, dict) else value
    table = []

    if isinstance(data, dict) and data.get("schema") == "evoquant.seconds-learning/1":
        rows = []
        for trial in data["trials"]:
            rows.append({"入场压力": f'{trial["pressure"]}%', "持有": f'{trial["holding"]} 秒' if trial["holding"] else "动态",
                         "训练净损益": trial["base"]["net"], "双费净损益": trial["stress"]["net"],
                         "成交": trial["base"]["fills"], "结果": trial["gate"]})
        return {"data": {**data, "path": value["path"].name}, "rows": rows, "curves": [], "truncated": False}
    if isinstance(data, dict) and data.get("schema") == "evoquant.seconds/1":
        rows = [{"信号时间 ms":f["signal_ms"],"成交时间 ms":f["fill_ms"],"方向":f["side"],
                 "价格":f["price"],"数量":f["quantity"],"持有毫秒":f["held_ms"],"原因":f["reason"]}
                for f in data["fills"][-30:]]
        summary = {k:v for k,v in data.items() if k!="fills"}
        summary.update(text_report=value["path"].name,fill_count=len(data["fills"]))
        return {"data":summary,"rows":rows,"curves":[],"truncated":len(data["fills"])>30}
    if isinstance(data, dict) and data.get("schema") == "evoquant.managed/1":
        return {"data":data,"rows":[],"curves":[],"truncated":False}

    if isinstance(data, dict) and data.get("schema") == "evoquant.assessment/1":
        brief = {**data, "mode": value.get("feed_mode"),
                 "axes": [{**a, "items": a["items"][:12]} for a in data["axes"]]}
        return {"data": brief, "rows": [], "curves": [], "truncated": any(a["count"] > 12 for a in data["axes"])}

    def percent(x):
        return None if x is None else format(D(str(x)) * 100, ".2f") + "%"

    def metric(name, item, period=None):
        if not isinstance(item, dict):
            return
        x = item.get("metrics", item)
        if not isinstance(x, dict):
            return
        net = x.get("net_return", x.get("total_return"))
        draw = x.get("max_drawdown", x.get("max_dd"))
        if net is None and draw is None:
            return
        table.append(
            {
                "窗口": period or "全区间",
                "策略/情景": name,
                "模拟净收益": percent(net),
                "报告回撤": percent(draw),
                "手续费": x.get("fees", x.get("ledger", {}).get("fees") if isinstance(x.get("ledger"), dict) else None),
                "模拟成交": len(x["fills"]) if isinstance(x.get("fills"), list) else x.get("fills", x.get("n_fills")),
                "风控停止": x.get("risk_stopped", x.get("halted")),
            }
        )

    if isinstance(data, dict):
        if data.get("schema") == "evoquant.market-scan-report/1":
            labels = {
                "limit_touch": "盘中触板",
                "limit_close": "收盘封板",
                "intraday_ge5": "盘中+5%",
                "close_ge5": "收盘+5%",
            }
            for target, group in data["rankings"].items():
                for rank, candidate in enumerate(group, 1):
                    feat = data["features"][candidate["symbol"]]
                    table.append(
                        {
                            "目标": labels[target],
                            "排名": rank,
                            "股票代码": candidate["symbol"],
                            "板块": feat["sector"],
                            "得分（非概率）": candidate["score"],
                            "历史校准估计": percent(candidate["historical_calibrated_estimate"]),
                            "同板块上涨占比": percent(feat["factors"]["sector_breadth"]),
                            "同板块触板占比": percent(feat["factors"]["sector_limit_rate"]),
                        }
                    )
        if data.get("schema") == "evoquant.multiasset-data-audit/1":
            for asset in data["assets"]:
                issues = asset["issues"]
                blockers = asset["generic_compatibility"]["blockers"]
                table.append(
                    {
                        "资产": asset["symbol"],
                        "本地完整性": "通过" if not issues else "失败",
                        "通用组合兼容": "满足声明" if asset["generic_compatibility"]["compatible"] else "拒绝",
                        "数据问题": "；".join(i["message"] for i in issues) or "—",
                        "执行口径问题": "；".join(i["message"] for i in blockers) or "—",
                    }
                )
            for issue in data["cross_asset_issues"]:
                table.append(
                    {
                        "资产": "组合整体",
                        "本地完整性": "失败",
                        "通用组合兼容": "拒绝",
                        "数据问题": issue["message"],
                        "执行口径问题": "—",
                    }
                )
        if data.get("schema") == "evoquant.decision-learning/1":
            for i, fold in enumerate(data["folds"], 1):
                chosen = fold["selected"]
                metrics = fold["evaluation_selected"]["double_cost"]
                table.append(
                    {
                        "窗口": i,
                        "截至": fold["evaluate_through"],
                        "目标策略": "现金"
                        if chosen is None
                        else f"{chosen['lookback']} / {chosen['max_target_sessions']}",
                        "双成本模拟收益": percent(metrics["net_return"]),
                        "成交": metrics["fills"],
                        "研究门槛": "通过（未批准）" if fold["evaluation_gate_pass"] else "未晋级",
                    }
                )
        if data.get("schema") == "evoquant.factor-gate-diagnostics/1":
            known, recorded = data["known_training_failure_counts"], data["recorded_training_failure_counts"]
            labels = {"no_fills": "无成交", "risk_stopped": "风险停止", "negative_net_return": "负收益"}
            for key, label in labels.items():
                table.append({"训练门限": label, "真实人工观察数": known[key], "已记录回执数": recorded[key]})
        if data.get("schema") == "evoquant.vps-account-reconcile/1":
            labels = {
                "external_scope_cashflows": "外部净资金流",
                "gross_realized_fill_pnl": "已实现成交毛盈亏",
                "signed_trading_fees": "交易费用（带符号）",
                "signed_funding": "资金费（带符号）",
                "explicit_other_equity_adjustments": "其他已声明调整",
                "unrealized_pnl_change": "未实现盈亏变化",
                "equity_delta_minus_known_components": "权益变化减已知分量",
                "wallet_delta_minus_known_components": "钱包变化减已知分量",
                "opening_equity_minus_wallet_and_upnl": "期初权益与钱包及未实现盈亏差额",
                "closing_equity_minus_wallet_and_upnl": "期末权益与钱包及未实现盈亏差额",
                "opening_snapshot_upnl_minus_declared_positions": "期初快照与声明持仓未实现盈亏差额",
                "closing_snapshot_upnl_minus_declared_positions": "期末快照与声明持仓未实现盈亏差额",
                "opening_snapshot_upnl_minus_calculated_positions": "期初快照与计算持仓未实现盈亏差额",
                "closing_snapshot_upnl_minus_calculated_positions": "期末快照与计算持仓未实现盈亏差额",
            }
            for key, amount in (
                ("实际声明权益变化", data["equity_change"]),
                ("实际声明钱包变化", data["wallet_change"]),
                *data["known_components"].items(),
                *data["differences"].items(),
            ):
                is_diff = key in data["differences"]
                table.append(
                    {
                        "项目": labels.get(key, key),
                        "金额（USDT）": amount,
                        "说明": "未知或未提供"
                        if amount is None
                        else (
                            "与已知证据有差额"
                            if is_diff and D(amount) != 0
                            else "与已知证据一致，不代表完整"
                            if is_diff
                            else "本地声明 / 计算值"
                        ),
                    }
                )
            for field in (
                "missing_or_incomplete_monetary_streams",
                "missing_snapshot_fields",
                "missing_contract_specifications",
            ):
                for item in data[field]:
                    table.append({"项目": item, "金额（USDT）": None, "说明": "缺失或不完整证据"})
        for name, result in data.get("results", {}).items() if isinstance(data.get("results"), dict) else ():
            metric(name, result)
        if isinstance(data.get("result"), dict):
            metric("候选表达式", data["result"])
            for name, result in data.get("comparators", {}).items():
                metric(name, result)
        if isinstance(data.get("folds"), list):
            for i, fold in enumerate(data["folds"], 1):
                period = fold.get("held_out_market", f"第 {i} 窗")
                regimes = fold.get("test", fold.get("regimes", fold.get("holdout", {})))
                if isinstance(regimes, dict):
                    for mode, group in regimes.items():
                        if isinstance(group, dict):
                            if "net_return" in group and data.get("schema") == "evoquant.portfolio-study/1":
                                selected = fold.get("selected") or {}
                                label = {
                                    "candidate_base": "入选 · " + selected.get("mode", "") + " · 基础成本",
                                    "candidate_double_cost": "入选 · " + selected.get("mode", "") + " · 双倍成本",
                                    "equal_hold_benchmark": "等权持有 · 基础成本",
                                    "equal_hold_double_cost": "等权持有 · 双倍成本",
                                }.get(mode, mode)
                                if mode.startswith("paired_"):
                                    label = mode.replace("paired_multifactor_rotation_", "多因子轮动 / ").replace(
                                        "paired_equal_active_", "同期投票 / "
                                    ).replace("_double_cost", " 日 · 双倍成本").replace("_base", " 日 · 基础成本")
                                metric(label, group, period)
                                if mode.startswith("paired_multifactor_rotation_"):
                                    control = regimes[mode.replace("multifactor_rotation", "equal_active")]
                                    excess = D(group["net_return"]) - D(control["net_return"])
                                    table[-1]["相对同期投票"] = percent(excess) if group["fills"] and control["fills"] else "缺少成交"
                                continue
                            for name, metrics in group.get("metrics", group).items():
                                metric(f"{mode} / {name}", metrics, period)
        ref = data.get("reference")
        if isinstance(ref, dict):
            modes = {"base": "基础成本", "stress": "双倍成本", "cash": "现金",
                     "equal_weight_base": "等权基准", "equal_weight_stress": "等权双倍成本"}
            for i, h in enumerate(ref.get("holdouts", []), 1):
                for name, item in (h.get("strategy") or {}).items():
                    metric(modes.get(name, name), item, f"第 {i} 窗")
                    if "liquidity" in item:
                        liq = item["liquidity"]
                        table[-1].update({"参与率峰值": percent(liq["peak_prior_share"]),
                                          "开仓拒单": liq["blocked"]["entry"], "平仓拒单": liq["blocked"]["exit"]})
                for name, item in h.get("comparators", {}).items():
                    metric(modes.get(name, name), item, f"第 {i} 窗")
            if isinstance(ref.get("by_inst"), dict):
                table = [
                    {
                        "标的": name,
                        "成交数": x.get("n"),
                        "毛贡献": x.get("gross"),
                        "费用": x.get("fee"),
                        "净贡献": x.get("net"),
                    }
                    for name, x in ref["by_inst"].items()
                ]
        if isinstance(data.get("holdout"), list):
            for item in data["holdout"]:
                metric("双成本压力" if item.get("stress") else "留出原成本", item)
        if isinstance(data.get("windows"), list):
            for i, window in enumerate(data["windows"], 1):
                for item in window.get("runs", []):
                    metric("双成本压力" if item.get("stress") else "留出原成本", item, f"第 {i} 窗")
    if isinstance(value, dict) and isinstance(value.get("rows"), list):
        table = [
            {"日期": row[0], "开盘": row[1], "收盘": row[2], "成交量": row[3], "可交易": row[4]}
            for row in value["rows"][:200]
        ]
    elif isinstance(data, dict) and isinstance(data.get("tasks"), list):
        table = data["tasks"]
    if isinstance(data, dict) and data.get("schema") == "evoquant.factor-learning/1" and "quality_blocked_folds" in data:
        table = []
        for record in data["records"]:
            q = record["quality"]
            issues = _quality_summary(q)
            failures = record["training_failures"] or {}
            table.append({
                "训练截止": q["through"], "行情检查": issues or "未触发拦截",
                "学习": "已跳过" if issues else "已完成" if record["complete"] else "待续",
                "新增回执": record["new_training_receipts"], "无成交": failures.get("no_fills"),
                "风险停机": failures.get("risk_stop"), "基础亏损": failures.get("base_loss"),
                "压力亏损": failures.get("stress_loss"),
            })
    if isinstance(data, dict) and data.get("observed_quality"):
        q = data["observed_quality"]
        table = [{
            "模拟截止": q["through"],
            "行情提示": _quality_summary(q) or "未发现异常",
            "可交易日": q["active_sessions"],
            "最长日历间隔（天）": q["max_calendar_gap_days"],
            "最大声明延迟（秒）": q["max_declared_lag_seconds"],
        }]
    rows = project(table)
    if isinstance(value, dict):
        critical = {
            k: value[k]
            for k in (
                "path",
                "verified",
                "status",
                "count",
                "market",
                "stream",
                "eligible_for_generic_portfolio",
                "local_integrity_and_alignment_pass",
                "all_monetary_evidence_declared_complete",
                "full_review_evidence_declared_complete",
                "对账结论",
                "训练诊断结论",
                "new_gate_receipts",
                "new_training_receipts",
                "study_report_id",
                "holdout_ingested",
                "remaining_budget",
                "complete",
                "model_calls",
                "heldout_results_ingested",
                "generalization_verified",
            )
            if k in value
        }
        summary = {k: project(v) for k, v in critical.items()}
        for k, v in value.items():
            if k not in critical:
                summary[k] = project(v)
        # Verification/status are always carried from actual service, even when
        # nested ledgers consume the excerpt budget.
        if "verified" in critical:
            summary["verified"] = critical["verified"]
    else:
        summary = project(value)
    output = {"data": summary, "rows": rows, "truncated": truncated, "curves": verified_curve_series(value)}
    if isinstance(data, dict) and data.get("schema") in {"evoquant.vps-spot-reference/2","evoquant.vps-spot-reference/3"} and value.get("verified") is True:
        ref = data["reference"]
        assessment = ref["assessment"]
        output["review"] = {
            "raw": data["source"]["raw_capture_verified"],
            "qualified": ref["eligible_count"], "candidates": ref["candidate_count"],
            "passing": assessment["passing_windows"], "status": assessment["status"],
            "capacity": ref.get("liquidity_policy"),
            "windows": [{"excess": percent(w["stress_excess_over_equal_weight"]),
                         "failed": [k for k,v in w["axes"].items() if v is False]}
                        for w in assessment["windows"]],
        }
    return output
