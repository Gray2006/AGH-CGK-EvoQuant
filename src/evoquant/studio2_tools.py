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
from .market_audit_ui import HISTORICAL, MINUTE_FEED, SNAPSHOT, STAGES, file_limit
from .public_history import SOURCES
from .research_dispatch import DESKTOP
from .research_dispatch import dispatch as dispatch_research

D = Decimal
RUN_PATTERN = re.compile(
    r"(?:backtest|rolling|transfer|strategy|external-audit|external|sealed-review|portfolio|swap-research|"
    r"swap-window|vps-spot|vps-audit|mining|composed|committed-external|decision|evolution)-[a-f0-9]{32}|explore-[a-f0-9]{64}"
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
    "public-history", "公开历史与多周期检验", "cgk",
    "更新时下载公开行情并登记预测。离线复验只核对已有记录，不补记预测。",
    (choice("history_symbol","历史序列",tuple(SOURCES),"AAPL"),
     choice("history_mode","操作",("更新并评测","离线复验"),"更新并评测")),advanced=True,
)
add(
    "local-review", "本机语言模型复核", "cgk",
    "手动运行仅向本机 Ollama qwen2.5:7b 发送时点证据与专家评分。只生成未验证问题，不执行建议。",
    (file("cognition_input","金融认知或影子 JSON",".json",required=True),
     choice("model_permission","授权",("仅本地评分","允许本机模型复核"),"仅本地评分")),advanced=True,
)
add(
    "evidence-query", "金融证据问答", "cgk",
    "在本地检索时点证据，显示引文、来源及冲突，不调用外部模型。",
    (file("cognition_input","金融认知或影子 JSON",".json",required=True),text("question","问题","属于哪个行业？")),
)
add(
    "shadow-summary", "查看 EVO Server 状态", "cgk",
    "读取已同步的只读状态快照。摘要可检查文件是否变化，不能认证服务器身份。",
    (file("cognition_input","服务器状态 JSON",".json",required=True),),advanced=True,
)
add(
    "shadow-service-enable", "启用长期模拟研究", "cgk",
    "持续读取所选本地 JSON 的后续更新，保存文件路径。桌面退出后停止，重开自动恢复。只用于模拟研究。",
    (file("cognition_input","持续更新的影子 JSON",".json",required=True),
     integer("poll_seconds","检查间隔（秒）",300,10,86400),integer("lab_budget","探索预算",3,0,3)),
)
add(
    "shadow-service-control", "长期模拟研究管理", "cgk",
    "查看本工作区的运行状态、最近成功报告或停用定时任务。停用不解除模型暂停。",
    (choice("service_mode","操作",("查看状态","最近报告","停用"),"查看状态"),),
)
add(
    "financial-shadow-cycle", "金融研究统一调度", "cgk",
    "EVO Control · 一次完成影子研究、监控、竞技场登记和复盘。暂停或重叠时跳过探索。写入本工作区两本账本，不自动恢复。",
    (file("cognition_input","影子研究 JSON",".json",required=True),integer("lab_budget","探索预算",3,0,3)),
)
add(
    "financial-cognition",
    "金融认知核心研究",
    "cgk",
    "EVO Core · 读取本地专家证据或等间隔影子学习 JSON，母巢式核对冲突与成本；有缺口则转入待研究，不调用模型、不交易。",
    (file("cognition_input","本地金融认知输入 JSON",".json",required=True),),
)
add(
    "financial-shadow-lab", "自主探索与回滚演练", "cgk",
    "EVO Evolution · 只用训练区间，自动生成三项研究任务。校正后达标才进入模拟演练，退化时切回基准，不改变实际模型。",
    (file("cognition_input","影子研究 JSON",".json",required=True),integer("lab_budget","候选预算",3,0,3)),
    advanced=True,
)
add(
    "financial-shadow-review", "影子实验复盘", "cgk",
    "只读查询本工作区同市场、标的和周期的历史实验。单列重叠记录，复核建议不参与训练。",
    (file("cognition_input","指定范围与截止时点的影子研究 JSON",".json",required=True),),
    advanced=True,
)
add(
    "financial-shadow-arena", "影子模型竞技场", "cgk",
    "自动登记实验。训练期固定挑战者，留出与历史实验重叠时保留基准。仅供离线复核。",
    (file("cognition_input","影子研究 JSON",".json",required=True),),
    advanced=True,
)
add(
    "financial-shadow-monitor", "影子模型持续监控", "cgk",
    "在当前工作区记录暂停状态。恢复观察需人工复核并通过至少 8 个新时点的检验，仅用于模拟研究。",
    (file("cognition_input","追加历史后的影子研究 JSON",".json",required=True),
     choice("monitor_mode","监控操作",("记录观察","复核后恢复观察"),"记录观察")),
    advanced=True,
)
add(
    "financial-cognition-stress",
    "金融认知决策敏感度",
    "cgk",
    "固定加倍成本、流动性缺失、行情陈旧及风险预算拒绝的决策门限反事实，不是价格回测。",
    (file("cognition_input","同一金融研究输入 JSON",".json",required=True),),
    advanced=True,
)
add(
    "company-analysis",
    "公司分析评估",
    "company",
    "同一公司时点的经营说明、已披露财务、估值、增长、现金流、偿债及风险关注项；缺失陈旧明示，不输出买卖评分。",
    (file("company_input","本地授权公司财务与行情 JSON",".json",required=True),
     file("company_selection","同证券已有选股研究报告（可选）",".json"),
     file("company_allocation","同证券已有组合配权报告（可选）",".json"),
     text("company_quote_cache","已导入报价缓存标识（可选）",required=False),
     text("company_quote_provider","同一报价缓存来源，例如 local:source（可选）",required=False)),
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
    "ashare-selection",
    "A股主板分散选股与成本筛选",
    "strategy",
    "独立四种目标；原始排名、板块限额、风控排名及市场广度组合对照；历史校准和留出门槛，不承诺成交或概率。",
    (
        file("scan_manifest", "扫描清单 JSON", ".json", required=True),
        file("scan_roster", "逐日市场与板块名单 CSV", ".csv", required=True),
        file("scan_bars", "逐日行情 CSV", ".csv", required=True),
        file("scan_report", "待精确复验报告（可选）", ".json"),
    ),
    advanced=True,
)
add(
    "ashare-execution-model",
    "A股成交条件与净收益模型研究",
    "strategy",
    "三个训练头分别考虑可闭合成交、条件净收益和盈利；未结算不作零标签，严格校准和样本外门禁。",
    (
        file("scan_manifest", "扫描清单 JSON", ".json", required=True),
        file("scan_roster", "逐日市场与板块名单 CSV", ".csv", required=True),
        file("scan_bars", "逐日行情 CSV", ".csv", required=True),
        file("scan_report", "待精确复验报告（可选）", ".json"),
    ),
    advanced=True,
)
add(
    "market-batch-audit",
    "历史行情批量导入前审计",
    "data",
    "检查本地数据授权声明、逐日文件哈希、历史交易日、缺失日期与可用覆盖；不填补、不训练。",
    (file("batch_manifest","本地批量历史行情清单 JSON",".json",required=True),),
)
add(
    "market-batch-import",
    "批量导入历史行情归档",
    "data",
    "由已声明的本地授权数据创建新的不可变SQLite归档；缺日拒绝，不覆盖旧档案。",
    (file("batch_manifest","本地批量历史行情清单 JSON",".json",required=True),),
    advanced=True,
)
add(
    "retrospective-mainboard-audit",
    "公开历史样本质量审计（非PIT）",
    "data",
    "不假造历史可得时点或名单；检查有限公开样本实际缺行及普通价格带连续性。",
    (file("retro_manifest","本地公开历史样本清单 JSON",".json",required=True),),
    advanced=True,
)
add(
    "retrospective-mainboard-replay",
    "A股历史小样本规则回放（非PIT）",
    "strategy",
    "仅回放明确非PIT的完整观察样本与预设固定规则；不验证市场广泛收益、自动晋级或真实成交。",
    (file("retro_manifest","本地公开历史样本清单 JSON",".json",required=True),),
    advanced=True,
)
add(
    "retrospective-regimes",
    "公开历史样本多规则跨年对照",
    "strategy",
    "固定2024开发和2025新评价，反转、风险调整、样本广度与强基准；非PIT、不自动晋级。",
    (file("retro_manifest","本地两期研究清单 JSON",".json",required=True),),
    advanced=True,
)
add(
    SNAPSHOT,
    "盘中快照与板块覆盖",
    "data",
    "本地授权的批次快照、时间戳、覆盖、午休/重开审查；仅展示，不是收盘日线或实时预测。",
    (
        file("scan_manifest", "快照清单 JSON", ".json", required=True),
        file("scan_roster", "当日主板与板块名单 CSV", ".csv", required=True),
        file("scan_bars", "盘中快照 CSV", ".csv", required=True),
        file("scan_report", "已有报告（留空＝新建）", ".json"),
    ),
)
add(
    MINUTE_FEED,
    "分钟数据连续性审计",
    "data",
    "本地明确授权的批次记录；核对跨时段缺失、迟到、冲突及追加断点，不代表实时接入。",
    (
        file("feed_manifest", "分钟审计清单 JSON", ".json", required=True),
        file("feed_calendar", "显式交易日历 JSON", ".json", required=True),
        file("feed_batches", "分钟接收批次 JSONL", ".jsonl", required=True),
        file("feed_prior", "上一截止的审计回执（可选）", ".json"),
        file("feed_verify", "同截止待复验报告（可选）", ".json"),
    ),
)
add(
    "strategy-one",
    "运行自定义回测并复验",
    "strategy",
    "使用预设或编辑条件，只使用已知行情。",
    SOURCE + STRATEGY + CONF,
)
add(
    "strategy-grid",
    "训练选参并验证双倍成本",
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
    "strategy-evolution",
    "策略自主迭代学习",
    "strategy",
    "自动多轮：训练挖掘、冻结候选、不同时间段双成本验证、保留或回退；仅研究，不自动实盘部署。",
    SOURCE
    + (
        integer("train", "训练窗口", 80, 60, 240),
        integer("test", "验证窗口", 40, 22, 120),
        integer("gap", "隔离窗口", 1, 1, 30),
        integer("cycles", "自主迭代轮数", 3, 2, 4),
    )
    + CONF,
)
add(
    "strategy-learning",
    "持续学习（更新行情）",
    "strategy",
    "首次冻结训练候选；再次导入同一标的的追加完整日线后自动复验、迭代；没有成熟新增数据时等待，不重复学习，不改变模拟账本。",
    (
        file("csv", "同标的连续历史日线 CSV（必须）", ".csv", required=True),
        file("profile", "固定市场规则 JSON（必须）", ".json", required=True),
        integer("train", "训练窗口", 80, 60, 240),
        integer("test", "验证窗口", 40, 22, 120),
        integer("gap", "隔离窗口", 1, 1, 30),
    )
    + CONF,
    advanced=True,
)
add(
    "archive-strategy-learning",
    "归档行情持续学习",
    "strategy",
    "验证授权本地A股归档、交易日日历和普通涨跌停连续性；首日仅作前收锚点，成熟新增日线自动续接同一研究账本。",
    (
        file("archive", "原始冻结行情归档 SQLite", ".sqlite", required=True),
        file("calendar", "完整追加交易日列表 JSON（含前收首日）", ".json", required=True),
        file("profile", "同标的固定规则 JSON", ".json", required=True),
        text("as_of", "数据已知截至 UTC（YYYY-MM-DDTHH:MM:SSZ）"),
        integer("train", "训练窗口", 80, 60, 240),
        integer("test", "验证窗口", 40, 22, 120),
        integer("gap", "隔离窗口", 1, 1, 30),
        choice(
            "feedback_mode", "CGK 训练反馈（确认数据有权用于本地训练门限学习）", ("关闭", "授权本地训练门限"), "关闭"
        ),
        integer("feedback_budget", "每次 CGK 门限回执额度（0仅审计）", 32, 0, 128),
    )
    + CONF,
    advanced=True,
)
add(
    "promotion-review",
    "学习候选晋级与回退复核",
    "strategy",
    "独立逐轮复算冻结研究账本；两次不同合格事件才确认研究候选。只读，不改变账本或交易。",
    (
        file("journal", "停写并完成检查点的学习账本 SQLite", ".sqlite", required=True),
        file("csv", "同标的连续历史日线 CSV", ".csv", required=True),
        file("profile", "同标的固定规则 JSON", ".json", required=True),
        file("archive", "原始冻结行情归档 SQLite（可选）", ".sqlite"),
        text("archive_as_of", "归档已知截至 UTC（与归档配套）", required=False),
        file("review_report", "已有复核报告（可选）", ".json"),
    ),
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
    "external-audit",
    "独立外部证据审计",
    "strategy",
    "检测跨样本重复价格路径，保守阻断条件显著性推断；保留全部描述性结果。",
    (
        file("manifest", "外部清单", ".json", required=True),
        choice("mode", "研究范围", ("仅检查", "验证并复算"), "仅检查"),
    ),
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
    HISTORICAL,
    "A股历史研究验证链",
    "portfolio",
    "按阶段复验历史排名、T+1成本、净收益、共享资金组合及板块因子对照；不等于实盘或盈利。",
    (
        choice("stage", "研究阶段", STAGES, STAGES[0]),
        file("scan_manifest", "已授权日线清单 JSON", ".json", required=True),
        file("scan_roster", "逐日市场/板块名单 CSV", ".csv", required=True),
        file("scan_bars", "已验证收盘日线 CSV", ".csv", required=True),
        file("scan_report", "已有报告（留空＝新建）", ".json"),
    ),
)
add(
    "winrate-distillation",
    "策略蒸馏与净盈利胜率对照",
    "strategy",
    "按时间隔离训练两种教师及轻量学生；可选授权外部教师训练预测；固定5槽、原/双成本样本外对照，不自动晋级。",
    (
        file("scan_manifest", "本地主板历史清单 JSON", ".json", required=True),
        file("scan_roster", "逐日证券名单 CSV", ".csv", required=True),
        file("scan_bars", "逐日行情 CSV", ".csv", required=True),
        file("teacher_export", "授权外部教师训练预测（可选）", ".json"),
        file("scan_report", "待精确复验报告（可选）", ".json"),
    ),
    advanced=True,
)
add(
    "multi-teacher-fusion",
    "多教师可靠性融合与胜率对照",
    "strategy",
    "授权二至四个外教师；前向训练损失与相关分组仅用此前成熟样本，等权学生并列对照；无自动晋级。",
    (
        file("scan_manifest", "本地主板历史清单 JSON", ".json", required=True),
        file("scan_roster", "逐日证券名单 CSV", ".csv", required=True),
        file("scan_bars", "逐日行情 CSV", ".csv", required=True),
        file("teacher_bundle", "授权外部教师组合（可选）", ".json"),
        file("scan_report", "待精确复验报告（可选）", ".json"),
    ),
    advanced=True,
)
add(
    "liquidity-flow-audit",
    "真实历史量价与流向质量审计",
    "data",
    "验证已授权固定期间单池OHLC、双向量/金额/笔数、时间连续、EVO成交量映射；非实时流动性储备证明。",
    (file("flow_manifest", "本地同目录数据清单 JSON", ".json", required=True),),
    advanced=True,
)
add(
    "liquidity-teacher-replay",
    "量价流向模型执行复验",
    "strategy",
    "复算冻结五日决策、成本、风险、完整平仓周期；训练和阈值选择未重新验收。",
    (
        file("flow_manifest", "本地同目录数据清单 JSON", ".json", required=True),
        file("liquidity_report", "冻结模型研究报告 JSON", ".json", required=True),
    ),
    advanced=True,
)
add(
    "multi-asset-relative-audit",
    "多资产逐日覆盖与缺失审计",
    "data",
    "按声明的资产集合及日期核对真实观测文件，缺失日不填补，不计算分数或收益。",
    (file("relative_manifest", "本地多资产清单 JSON", ".json", required=True),),
    advanced=True,
)
add(
    "multi-asset-relative-replay",
    "多资产相对强弱与资金组合研究复验",
    "strategy",
    "固定两资产同日面板、成本压力与分段校准复算；分数模型训练未重新验证，无真实交易能力证明。",
    (
        file("relative_manifest", "本地多资产清单 JSON", ".json", required=True),
        file("relative_report", "冻结研究报告 JSON", ".json", required=True),
    ),
    advanced=True,
)
add(
    "spot-teacher-replay",
    "真实历史单资产模型执行复验",
    "strategy",
    "选择本地真实历史代理CSV和已冻结研究报告；独立重放成本、成交、回撤及完整平仓胜率。不能证明重新训练。",
    (
        file("spot_csv", "授权单资产日线 CSV", ".csv", required=True),
        file("spot_report", "冻结模型研究报告 JSON", ".json", required=True),
    ),
    advanced=True,
)
add(
    "strategy-sleeve-allocation",
    "策略组合配权与资金储备",
    "portfolio",
    "仅训练期已复验策略，按信号重叠与双成本净收益相关性筛选；固定槽权重，闲置权重留现金，不读取未来数据。",
    (file("allocation_plan","本地组合研究计划 JSON",".json",required=True),
     file("allocation_policy","自定冻结配权规则（可选）",".json")),
)
add(
    "strategy-sleeve-evaluate",
    "冻结策略组合后续复盘",
    "portfolio",
    "复算训练配置后才打开声明的后续行情；原始/双成本、同风险等权基准、费用后仓位与现金约束。",
    (file("allocation_plan","同一组合研究计划 JSON",".json",required=True),
     file("allocation_report","冻结配权报告 JSON",".json",required=True)),
)
add(
    "portfolio-attribution",
    "组合盈亏归因与同成本基准复盘",
    "portfolio",
    "逐日精确拆解隔夜/日内/费用/滑点，逐资产和月度超额贡献，回撤恢复与跟踪误差；同标的同成本基准。",
    (
        runid("run", "已生成的组合研究目录", ("portfolio-",)),
        file("attribution_report", "待精确复验报告（可选）", ".json"),
    ),
    advanced=True,
)
add(
    "portfolio-shock",
    "组合极端行情冲击",
    "portfolio",
    "冻结既有组合清单和历史持仓；在每个收盘估值施加预先声明的价格冲击（非实际成交、非预测）。",
    (
        runid("run", "已生成的组合研究目录", ("portfolio-",)),
        file("shock_plan", "明确冲击方案 JSON（留空＝固定10%与25%示例）", ".json"),
        file("shock_report", "已有冲击报告（可选）", ".json"),
    ),
    advanced=True,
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
    "仅模拟事件 JSONL，原子写入 EVO Desktop 本地账本。",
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
    HP + (integer("sessions", "每轮会话数（最多256）", 64, 1, 256),),
)
add(
    "history-resume",
    "继续历史模拟",
    "history-paper",
    "相同数据、相同绑定账本续跑。",
    HP + (integer("sessions", "每轮会话数（最多256）", 64, 1, 256),),
)
add("history-verify", "只读复验历史模拟", "history-paper", "不追加会话。", HP, advanced=True)
add(
    "quote-import-batch",
    "批量刷新本地授权行情",
    "live",
    "同一来源市场最多6500条报价，单事务校验，失败/重复/时效状态明确，不调用网络或交易。",
    (alias("报价缓存标识"),file("quote_batch","授权本地行情批次 JSON",".json",required=True)),
    advanced=True,
)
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
    "task-history",
    "查看跨会话任务记录",
    "history",
    "只读显示开始、完成与未确认状态。不自动重跑，也不代表报告已经重新验证。",
    (integer("limit", "最近任务数", 30, 1, 100),),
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
        from .shadow_service import Worker

        self.workspace = workspace.resolve()
        self.worker = Worker(self.workspace)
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
            not p.is_file() or p.suffix.lower() not in f.extensions or p.stat().st_size > file_limit(action, key)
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
            try:
                if (
                    RUN_PATTERN.fullmatch(p.name)
                    and not p.is_symlink()
                    and p.is_dir()
                    and p.resolve().parent == self.workspace
                ):
                    # UUID lexical order is random, not creation/update order.
                    result.append((p.stat().st_mtime_ns, p.name))
            except OSError:
                continue
        return [name for _, name in sorted(result, reverse=True)[:300]]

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
            raise ValueError("EVO Desktop 管理目录重定向")
        path = folder / f"{family}-{name}{suffix}"
        if path.is_symlink() or path.resolve().parent != folder.resolve():
            raise ValueError("EVO Desktop 管理文件重定向")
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

    def execute(self, action, values, *, recoverable_id=None):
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
        if action == "cn-daily":
            from .cn_daily import run
            from .report import digest

            folder = self._owned_path("cn-daily", digest(str(a["folder"]).encode())[:20], "")
            result = run(a["folder"], count=a["count"], cache=self._daily_cache, tracking=folder)
            if result.get("tracking"):
                result = {**result, "tracking": {**result["tracking"], "today": result["tracking"]["today"][:12]}}
            return result
        if action == "task-history":
            from .desktop_task_log import DesktopTaskLog

            return {"schema": "evoquant.desktop-task-history/1", "tasks": DesktopTaskLog(w).recent(a["limit"])}
        if action == "preview":
            return svc.preview(csv, profile)
        if action in (HISTORICAL, SNAPSHOT):
            from .market_audit_ui import execute

            if recoverable_id is not None and (
                not isinstance(recoverable_id, str) or not re.fullmatch(r"[a-f0-9]{32}", recoverable_id)
            ):
                raise ValueError("invalid internal recoverable job identity")
            return execute(
                action,
                a,
                self._owned_path(action, recoverable_id or uuid4().hex, ".json"),
                recoverable=recoverable_id is not None,
            )
        if action == MINUTE_FEED:
            from .market_audit_ui import execute_feed

            return execute_feed(a, self._owned_path(MINUTE_FEED, uuid4().hex, ".json"))
        if action in ("liquidity-flow-audit", "liquidity-teacher-replay"):
            from .liquidity_flow import _read_report, audit_manifest, replay_report
            from .strategy_research import write_report

            result = (audit_manifest(a["flow_manifest"]) if action == "liquidity-flow-audit"
                      else replay_report(a["flow_manifest"], _read_report(a["liquidity_report"])))
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target, result)
            return {"path": target, "verified": False, "report": result}
        if action in ("multi-asset-relative-audit", "multi-asset-relative-replay"):
            from .multi_asset_relative import audit_manifest, read_report, replay
            from .strategy_research import write_report

            result = (audit_manifest(a["relative_manifest"]) if action == "multi-asset-relative-audit"
                      else replay(a["relative_manifest"], read_report(a["relative_report"])))
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target, result)
            return {"path": target, "verified": False, "report": result}
        if action == "spot-teacher-replay":
            from . import market_rank_audit as ra
            from . import market_scan as ms
            from .spot_teacher_replay import verify_execution
            from .strategy_research import write_report

            report = json.loads(ms._read(a["spot_report"], file_limit(action, "spot_report")),
                                object_pairs_hook=ra._unique)
            result = verify_execution(ms._read(a["spot_csv"], file_limit(action, "spot_csv")), report)
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target, result)
            return {"path": target, "verified": False, "report": result}
        if action == "multi-teacher-fusion":
            from . import market_rank_audit as ra
            from . import market_scan as ms
            from .report import encoded
            from .teacher_fusion import evaluate

            cfg = json.loads(ms._read(a["scan_manifest"], file_limit(action, "scan_manifest")),
                             object_pairs_hook=ra._unique)
            report = evaluate(cfg, ms._read(a["scan_roster"], file_limit(action, "scan_roster")),
                              ms._read(a["scan_bars"], file_limit(action, "scan_bars")),
                              ms._read(a["teacher_bundle"], file_limit(action, "teacher_bundle"))
                              if a["teacher_bundle"] else None)
            raw = encoded(report)
            if a["scan_report"] and ms._read(a["scan_report"], file_limit(action, "scan_report")) != raw:
                raise ValueError("多教师研究报告复验不一致")
            target = self._owned_path(action, uuid4().hex, ".json")
            with target.open("xb") as f:
                f.write(raw)
            compact = {k: report[k] for k in ("schema", "target", "dataset_kind", "as_of", "summaries",
                       "declared_history_gate", "automatic_promotion", "live_eligible", "warning")}
            compact["training"] = {k: report["training"][k] for k in ("status", "sampled", "known",
                                   "oof_samples", "teacher_training_keys_sha256", "teachers", "external_teachers")
                                   if k in report["training"]}
            return {"path": target, "verified": a["scan_report"] is not None, "report": compact}
        if action == "winrate-distillation":
            from . import market_rank_audit as ra
            from . import market_scan as ms
            from .report import encoded
            from .winrate_distillation import evaluate

            cfg = json.loads(ms._read(a["scan_manifest"], file_limit(action, "scan_manifest")),
                             object_pairs_hook=ra._unique)
            report = evaluate(cfg, ms._read(a["scan_roster"], file_limit(action, "scan_roster")),
                              ms._read(a["scan_bars"], file_limit(action, "scan_bars")),
                              ms._read(a["teacher_export"], file_limit(action, "teacher_export"))
                              if a["teacher_export"] else None)
            raw = encoded(report)
            if a["scan_report"] and ms._read(a["scan_report"], file_limit(action, "scan_report")) != raw:
                raise ValueError("蒸馏研究报告复验不一致")
            target = self._owned_path(action, uuid4().hex, ".json")
            with target.open("xb") as f:
                f.write(raw)
            compact = {k: report[k] for k in ("schema", "target", "dataset_kind", "as_of", "summaries",
                       "declared_history_gate", "automatic_promotion", "live_eligible", "warning")}
            compact["training"] = {k: report["training"][k] for k in ("status", "sampled", "known",
                                   "oof_samples", "teacher_training_keys_sha256", "external_teacher")
                                   if k in report["training"]}
            return {"path": target, "verified": a["scan_report"] is not None, "report": compact}
        if action == "promotion-review":
            from .market import load_market, load_profile
            from .promotion_review import review
            from .report import encoded
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            report = review(
                a["journal"],
                load_market(csv, load_profile(profile)),
                archive=a["archive"],
                archive_as_of=a["archive_as_of"],
            )
            if a["review_report"] and encoded(read_object(a["review_report"], REPORT_LIMIT)) != encoded(report):
                raise ValueError("学习晋级复核报告不一致")
            target = self._owned_path("promotion-review", uuid4().hex, ".json")
            write_report(target, report)
            return {
                "path": target,
                "verified": a["review_report"] is not None,
                "研究状态": report["status"],
                "事件数": report["event_count"],
                "自动部署": False,
                "实盘资格": False,
                "report": report,
            }
        if action in ("strategy-sleeve-allocation","strategy-sleeve-evaluate"):
            from .strategy_research import REPORT_LIMIT, read_object, write_report
            from .strategy_sleeve_allocation import allocate, evaluate

            if action=="strategy-sleeve-allocation":
                report=allocate(a["allocation_plan"],read_object(a["allocation_policy"],65536) if a["allocation_policy"] else None)
                summary=report
            else:
                allocation=read_object(a["allocation_report"],REPORT_LIMIT)
                report=evaluate(a["allocation_plan"],allocation)
                summary={k:v for k,v in report.items() if k!="portfolio"}
                summary["portfolio"]={"results":{k:{"metrics":v["metrics"]} for k,v in report["portfolio"]["results"].items()},
                                      "execution_integrity":report["portfolio"]["execution_integrity"]}
            target=self._owned_path(action,uuid4().hex,".json")
            write_report(target,report)
            return {"path":target,"verified":False,"report":summary}
        if action == "local-review":
            from .financial_cognition import read
            from .local_advisor import review

            return {"report":review(read(a["cognition_input"]), approved=a["model_permission"]=="允许本机模型复核")}
        if action in ("public-history", "evidence-query", "shadow-summary"):
            from .financial_cognition import read
            from .research_brief import answer, inspect_summary

            if action == "public-history":
                from .public_history import refresh, verify

                operation = verify if a["history_mode"] == "离线复验" else refresh
                report = operation(w, a["history_symbol"])
            elif action == "evidence-query":
                report = answer(read(a["cognition_input"]), a["question"])
            else:
                report = inspect_summary(read(a["cognition_input"]))
            return {"report":report}
        if action in ("shadow-service-enable", "shadow-service-control"):
            from . import shadow_service

            if action == "shadow-service-enable":
                report = shadow_service.enable(w, a["cognition_input"], a["poll_seconds"], a["lab_budget"])
            elif a["service_mode"] == "停用":
                report = shadow_service.disable(w)
            elif a["service_mode"] == "最近报告":
                return {"report":shadow_service.latest(w)}
            else:
                return {"report":shadow_service.status(w)}
            self.worker.wake.set()
            return {"report":report}
        if action in DESKTOP:
            from .financial_cognition import read
            from .strategy_research import write_report

            report = dispatch_research(action, read(a["cognition_input"]), workspace=self.workspace,
                              budget=a.get("lab_budget",3), resume=a.get("monitor_mode")=="复核后恢复观察")
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target, report)
            return {"path":target,"verified":False,"report":report}
        if action == "company-analysis":
            from .company_analysis import analyze_company_file, company_quote_context, research_context
            from .strategy_research import write_report

            report=analyze_company_file(a["company_input"])
            if a["company_selection"] or a["company_allocation"]:
                report["research_context"]=research_context(report,a["company_selection"],a["company_allocation"])
            cache, provider = a["company_quote_cache"], a["company_quote_provider"]
            if cache or provider:
                from .live_data import QuoteStore

                if not cache or not provider or not ALIAS.fullmatch(cache):
                    raise ValueError("须同时指定合法报价缓存标识与来源")
                report["current_quote_context"] = company_quote_context(
                    report, QuoteStore(self._owned_path("quotes",cache)), provider)
            target=self._owned_path(action,uuid4().hex,".json")
            write_report(target,report)
            return {"path":target,"verified":False,"report":report}
        if action == "retrospective-regimes":
            from .retrospective_regimes import evaluate, load
            from .strategy_research import write_report

            report = evaluate(*load(a["retro_manifest"]))
            target = self._owned_path(action,uuid4().hex,".json")
            write_report(target,report)
            summary = {k:v for k,v in report.items() if k != "outputs"}
            summary["outputs"] = {stage:{arm:{cost:{"summary":r["summary"]} for cost,r in costs.items()}
                                  for arm,costs in arms.items()} for stage,arms in report["outputs"].items()}
            return {"path":target,"verified":False,"report":summary}
        if action in ("retrospective-mainboard-audit","retrospective-mainboard-replay"):
            from .retrospective_mainboard import audit, load, replay
            from .strategy_research import write_report

            spec,bars=load(a["retro_manifest"])
            report = replay(spec,bars) if action=="retrospective-mainboard-replay" else audit(spec,bars)
            target = self._owned_path(action,uuid4().hex,".json")
            write_report(target,report)
            return {"path":target,"verified":False,"report":report}
        if action in ("market-batch-audit","market-batch-import"):
            from .market_batch_import import audit_batch, import_new
            from .strategy_research import write_report

            archive = None
            if action == "market-batch-import":
                archive = self._owned_path(action,uuid4().hex,".sqlite3")
                report = import_new(a["batch_manifest"],archive)
            else:
                report = audit_batch(a["batch_manifest"])
            target = self._owned_path(action,uuid4().hex,".json")
            write_report(target,report)
            return {"path":target,"archive_path":archive.name if archive else None,"verified":False,"report":report}
        if action == "ashare-execution-model":
            from . import market_rank_audit as ra
            from . import market_scan as ms
            from .ashare_execution_model import evaluate
            from .report import encoded
            from .strategy_research import write_report

            cfg = json.loads(ms._read(a["scan_manifest"],65536),object_pairs_hook=ra._unique)
            report = evaluate(cfg,ms._read(a["scan_roster"],160<<20),ms._read(a["scan_bars"],160<<20))
            expected = a["scan_report"]
            if expected and ms._read(expected,100<<20) != encoded(report):
                raise ValueError("A股成交条件报告不一致")
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target,report)
            return {"path":target,"verified":False,"report":{k:v for k,v in report.items() if k != "records"}}
        if action == "ashare-selection":
            from . import market_rank_audit as ra
            from . import market_scan as ms
            from .ashare_selection import evaluate
            from .report import encoded
            from .strategy_research import write_report

            cfg = json.loads(ms._read(a["scan_manifest"],65536),object_pairs_hook=ra._unique)
            report = evaluate(cfg,ms._read(a["scan_roster"],160<<20),ms._read(a["scan_bars"],160<<20))
            expected = a["scan_report"]
            if expected and ms._read(expected,100<<20) != encoded(report):
                raise ValueError("A股选股报告不一致")
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target,report)
            # No entire historical detailed cohort arrays sent to the WebView.
            summary = {k:v for k,v in report.items() if k != "records"}
            return {"path":target,"verified":False,"report":summary}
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
        if action == "strategy-evolution":
            return svc.strategy_evolution(
                w, csv, profile, config, train=a["train"], test=a["test"], gap=a["gap"], cycles=a["cycles"]
            )
        if action == "archive-strategy-learning":
            from .archive_learning import convert
            from .evolution_journal import advance, export_report
            from .market import load_profile
            from .market_archive import _input_json

            market, capture = convert(a["archive"], _input_json(a["calendar"]), a["as_of"], load_profile(profile))
            config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
            journal = self._owned_path("strategy-learning", "journal")
            r = advance(
                journal, market, config, train=a["train"], test=a["test"], gap=a["gap"], archive_receipt=capture
            )
            r["archive_input"] = capture
            receipt = export_report(journal.parent, r)
            if a["feedback_mode"] == "授权本地训练门限":
                import sqlite3

                from .evolution_feedback import learn_frozen_training

                feedback_db = self._owned_path("strategy-learning", "cgk-feedback")
                try:
                    feedback = learn_frozen_training(
                        market, r["journal"], feedback_db, consent=True, budget=a["feedback_budget"]
                    )
                except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                    # Research already committed independently; report a separate feedback failure.
                    feedback = {"status": "unavailable", "error": str(exc)[:240], "automatic_deployment": False}
                r = {**r, "cgk_feedback": feedback, "original_research_receipt": receipt.name}
                receipt = export_report(journal.parent, r)
            return {"path": receipt, "verified": r["replayed_state"], "source": "已验证声明归档", "report": r}
        if action == "strategy-learning":
            from .evolution_journal import advance, export_report
            from .market import load_market, load_profile

            market = load_market(csv, load_profile(profile))
            config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
            journal = self._owned_path("strategy-learning", "journal")
            r = advance(journal, market, config, train=a["train"], test=a["test"], gap=a["gap"])
            receipt = export_report(journal.parent, r)
            return {"path": receipt, "verified": r["replayed_state"], "source": "声明的本地市场档案", "report": r}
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
        if action == "external-audit":
            return svc.external_evidence_experiment(w, a["manifest"], evaluate=a["mode"] == "验证并复算")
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
        if action == "portfolio-attribution":
            from .portfolio_attribution import audit
            from .report import encoded
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            result = audit(a["run"] / "manifest.json")
            if a["attribution_report"] and encoded(read_object(a["attribution_report"], REPORT_LIMIT)) != encoded(result):
                raise ValueError("组合盈亏归因报告复验不一致")
            target = self._owned_path(action, uuid4().hex, ".json")
            write_report(target, result)
            summary = {k: result[k] for k in ("schema", "currency", "assets", "benchmark", "warning")}
            summary["pairs"] = {
                k: {n: v[n] for n in ("strategy_totals_minor", "benchmark_totals_minor", "excess_totals_minor",
                    "excess_by_asset_minor", "end_return_difference", "relative_wealth_minus_one", "risk", "monthly")}
                for k, v in result["pairs"].items()
            }
            return {"path": target, "verified": a["attribution_report"] is not None, "report": summary}
        if action == "portfolio-shock":
            from .portfolio_shock import audit, default_plan
            from .report import encoded
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            manifest = a["run"] / "manifest.json"
            plan = read_object(a["shock_plan"]) if a["shock_plan"] else default_plan(manifest)
            result = audit(manifest, plan)
            if a["shock_report"] and encoded(read_object(a["shock_report"], REPORT_LIMIT)) != encoded(result):
                raise ValueError("组合冲击报告复验不一致")
            target = self._owned_path("portfolio-shock", uuid4().hex, ".json")
            write_report(target, result)
            summary = {
                k: result[k] for k in ("schema", "currency", "session", "scenarios", "warning", "automatic_promotion")
            }
            summary["results"] = {
                key: {
                    "scenarios": {
                        ident: {
                            "status": case["status"],
                            "exposed_sessions": case["exposed_sessions"],
                            "loss_limit_breach_sessions": case["loss_limit_breach_sessions"],
                            "drawdown_limit_breach_sessions": case["drawdown_limit_breach_sessions"],
                            "stressed_cap_breach_sessions": case["stressed_cap_breach_sessions"],
                            "worst_loss": case["worst_loss_witness"]["immediate_loss"]
                            if case["worst_loss_witness"]
                            else None,
                            "worst_drawdown": case["worst_drawdown_witness"]["drawdown_from_unshocked_high_water"]
                            if case["worst_drawdown_witness"]
                            else None,
                        }
                        for ident, case in variant["scenarios"].items()
                    }
                }
                for key, variant in result["results"].items()
            }
            return {
                "path": target,
                "verified": a["shock_report"] is not None,
                "source": "local declared portfolio research",
                "report": summary,
            }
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
                args.append("--create-only")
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
        if action == "quote-import-batch":
            from .live_data import QuoteStore, read_local_quote_batch

            quotes=read_local_quote_batch(a["quote_batch"])
            path=self._owned_path("quotes",a["alias"])
            store=QuoteStore(path) if path.exists() else QuoteStore.create(path)
            rows=store.ingest_local_batch(quotes)
            counts={}
            for r in rows:
                k=r["last_result"]
                counts[k]=counts.get(k,0)+1
            return {"schema":"evoquant.local-quote-batch-result/1","count":len(rows),
                    "result_counts":counts,"fresh_for_display":sum(r["fresh_for_display"] for r in rows),
                    "visible_statuses":rows[:20],"additional_statuses":max(0,len(rows)-20),
                    "network_calls":0,"execution_enabled":False}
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
                ("evolution-", svc.reopen_evolution),
                ("portfolio-", svc.reopen_portfolio),
                ("external-audit-", svc.reopen_external_evidence),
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
        from .market_audit_ui import rows as market_audit_rows

        table.extend(market_audit_rows(data))
        if data.get("schema") == "evoquant.liquidity-flow-audit/1":
            for period in data["periods"]:
                table.append({"阶段": period["role"], "开始": period["start"], "结束": period["end"],
                              "完整日": period["days"], "成交笔数": period["swaps"],
                              "交易者侧买UNI笔数": period["buy_uni_swaps"], "交易者侧卖UNI笔数": period["sell_uni_swaps"],
                              "UNI量": period["base_volume"], "USDC量": period["quote_volume"],
                              "数量方向净差占比": percent(period["quantity_imbalance"]), "逐日对账": "通过"})
        if data.get("schema") == "evoquant.liquidity-teacher-execution-replay/1":
            for stage, arms in data["outputs"].items():
                for arm, a in arms.items():
                    for cost, result in a["costs"].items():
                        m,c=result["metrics"],result["cycles"]
                        table.append({"阶段": stage, "成本": cost, "模型": arm,
                                      "执行复验": "通过（非重新训练）", "模拟净收益": percent(m["net_return"]),
                                      "回撤": percent(m["max_drawdown"]), "目标活跃天": a["active_decision_days"],
                                      "完整平仓周期": c["closed_cycles"], "盈利周期": c["wins"],
                                      "平仓胜率": percent(c["closed_cycle_win_rate"])})
        if data.get("schema") == "evoquant.multi-asset-relative-coverage/1":
            for period in data["periods"]:
                table.append({"资产": period["symbol"], "阶段": period["role"],
                              "应有日数": period["expected"], "观察日数": period["observed"],
                              "缺失日数": len(period["missing_dates"]), "完整": period["complete"]})
        if data.get("schema") == "evoquant.multi-asset-relative-replay/1":
            for stage, arms in data["outputs"].items():
                for arm, costs in arms.items():
                    for cost, result in costs.items():
                        table.append({"阶段": stage, "模型": arm, "成本": cost,
                                      "执行复验": "通过（非重新训练）", "模拟净收益": percent(result["net_return"]),
                                      "回撤": percent(result["max_drawdown"]), "已完成周期": result["closed_cycles"],
                                      "盈利周期": result["wins"], "胜率": percent(result["win_rate"]),
                                      "盈亏比": result["payoff_ratio"], "盈利因子": result["profit_factor"]})
        if data.get("schema") == "evoquant.spot-teacher-execution-replay/1":
            for stage, group in data["outputs"].items():
                for cost, arms in group["costs"].items():
                    for arm, result in arms.items():
                        m, c = result["metrics"], result["cycles"]
                        table.append({"阶段": stage, "成本": cost, "模型": arm,
                                      "执行复验": "已通过（未重新训练）", "模拟净收益": percent(m["net_return"]),
                                      "回撤": percent(m["max_drawdown"]), "完整平仓周期": c["closed_cycles"],
                                      "盈利周期": c["wins"], "平仓胜率": percent(c["closed_cycle_win_rate"]),
                                      "期末未平仓": c["open_cycle"], "手续费": m["fees"]})
        if data.get("schema") == "evoquant.portfolio-attribution/1":
            for variant, pair in data["pairs"].items():
                for asset, components in pair["excess_by_asset_minor"].items():
                    table.append({"成本": variant, "范围": asset,
                                  "隔夜超额（分）": components["overnight_minor"],
                                  "日内超额（分）": components["intraday_minor"],
                                  "手续费差（分）": components["fee_impact_minor"],
                                  "滑点差（分）": components["slippage_impact_minor"],
                                  "净超额（分）": components["net_pnl_minor"]})
                for month in pair["monthly"]:
                    v = month["excess_components_minor"]
                    table.append({"成本": variant, "范围": month["month"],
                                  "隔夜超额（分）": v["overnight_minor"], "日内超额（分）": v["intraday_minor"],
                                  "手续费差（分）": v["fee_impact_minor"], "滑点差（分）": v["slippage_impact_minor"],
                                  "净超额（分）": v["net_pnl_minor"]})
        if data.get("schema") in ("evoquant.winrate-distillation/1", "evoquant.multi-teacher-fusion/1"):
            arm_names = {"student": "蒸馏学生", "equal_student": "等权学生", "hard_only": "硬标签同构基线",
                         "teacher_ensemble": "双教师集成", "expected_net": "预期净收益基线", "heuristic": "固定因子"}
            for block, study in data["summaries"].items():
                for cost, variant in study["costs"].items():
                    for arm, m in variant["arms"].items():
                        table.append({"阶段": block, "成本倍数": cost, "模型": arm_names[arm],
                                      "计划槽位": m["planned_slots"], "盈利成交": m["wins"],
                                      "计划胜率下界": percent(m["planned_win_lower"]),
                                      "计划胜率上界": percent(m["planned_win_upper"]),
                                      "已平仓胜率": percent(m["closed_net_positive_rate"]),
                                      "平均队列净收益": percent(m["mean_all_cohort_net_return"]),
                                      "未结算槽位": m["unresolved_slots"]})
        if data.get("schema") == "evoquant.strategy-sleeve-allocation/1":
            for asset in data["assets"]:
                table.append({"资产":asset["symbol"],"活跃策略":asset["active_slots"],
                              "单槽投票权":percent(asset["slot_vote"]),"预留现金投票":percent(asset["cash_vote"]),
                              "最大资产研究目标":percent(asset["maximum_asset_target_if_all_votes_on"]),
                              "全局现金储备目标":percent(data["policy"]["global_cash_reserve"])})
                for c in asset["checks"]:
                    table.append({"资产":asset["symbol"],"训练候选":c["candidate"][:12],"状态":c["status"],
                                  "原因":"；".join(c["reasons"]) or "—"})
        if data.get("schema") == "evoquant.strategy-sleeve-evaluation/1":
            for arm,x in data["portfolio"]["results"].items():
                m=x["metrics"]
                table.append({"研究策略":arm,"净收益":percent(m["net_return"]),
                              "最大回撤":percent(m["max_drawdown"]),"模拟成交":m["fills"],
                              "费用后超限成交":m["post_buy_cap_breach_fills"],"标记超限会话":m["marked_cap_breach_sessions"]})
        service_names = {"disabled":"已停用","scheduled":"等待运行","completed":"已完成","unchanged":"行情未变化","retry":"等待重试"}
        if data.get("schema") == "evoquant.service-summary/1":
            state = data["state"]
            table.append({"快照":"已过期" if data["stale"] else "近期导出","服务器身份":"未认证",
                          "状态":service_names[state["status"]],"完成轮次":state["runs"],"连续失败":state["failures"],
                          "数据时点":state["as_of"],"最近决策":state["decision"]})
        if data.get("schema") == "evoquant.local-review/1":
            numeric = data["numeric"]
            table.append({"标的":data["request"]["instrument"],"研究评分":numeric["research_score"],
                          "双倍成本后基点":numeric["declared_double_cost_edge_bps"],"原处置":numeric["disposition"],
                          "复核状态":data["status"],"请求次数":data["model_calls"]})
            for item in (data["advisory"] or {}).get("proposals",[]):
                table.append({"未验证问题":item["question"],"引用":", ".join(item["evidence_ids"]),"研究动作":item["action"]})
        if data.get("schema") == "evoquant.evidence-answer/1":
            table.append({"问题":data["question"],"标的":data["request"]["instrument"],"时点":data["request"]["as_of"],"数据类型":data["dataset_kind"],
                          "检索结果":data["answer"]})
            for fact in data["citations"]:
                table.append({"证据":fact["id"],"来源":fact["source"],"可用时点":fact["available_at"],
                              "原文":fact["object"]})
        if data.get("schema") == "evoquant.public-history/1":
            table.append({"标的":data["symbol"],"开始":data["first"],"结束":data["last"],
                          "追加":data["appended"],"空值":data["missing"],"来源":data["url"],"获取时间":data["received_at"]})
        if data.get("schema") in ("evoquant.public-history/1","evoquant.forward-replay/1") and "forward" in data:
            forward = data["forward"]
            table.append({"标的":data["symbol"],"初始冻结截止":forward["frozen_through"],"最新观察":forward["through"],
                          "新增观察点":forward["new_observations"],"完整窗口":forward["completed_windows"],
                          "处理":"离线复验通过" if data.get("verified") else "已更新"})
            audit = data.get("prospective")
            if audit:
                latest = audit["latest"]
                table.append({"预测台账":"尚未建立" if not latest else "行情过旧，暂停预测" if latest["age_days"]>7 else "仅本机时间，未经独立认证",
                              "已记录批次":audit["batches"],"过期批次":audit["stale_batches"]})
                for score in audit["scores"]:
                    pending = score["pending"]
                    table.append({"前瞻期数":score["horizon"],"已登记":score["issued"],"已到期计分":score["scored"],
                                  "排除补录":score["excluded_backfill"],"待验证上涨概率":pending["probability"] if pending else None,
                                  "预测误差":score["brier"],"中性基准误差":score["neutral_brier"]})
            for model in forward["models"]:
                table.append({"观察期":model["horizon"],"增量更新":model["updates"],"评测数":model["scored"],
                              "累计概率误差":model["brier"],"冻结基准":model["baseline_brier"],
                              "状态":"已回滚" if model["rollback"] else "仅影子观察",
                              "回滚日期":(model["rollback"] or {}).get("end")})
            labels = {"insufficient": "不足三窗", "consistent": "每窗改善", "mixed": "改善不稳定", "no_improvement": "无改善"}
            for review in forward.get("restart_trials", {}).get("review", []):
                table.append({"独立重训观察期":review["horizon"],"改善窗口":review["improved"],
                              "完整窗口":review["windows"],"平均概率误差改善":review["mean_gain"],
                              "最差概率误差改善":review["worst_gain"],"仅研究":labels[review["evidence"]]})
        if data.get("schema") == "evoquant.shadow-service/1":
            from datetime import UTC, datetime

            def local_stamp(key):
                return datetime.fromtimestamp(data[key],UTC).strftime("%Y-%m-%d %H:%M:%S") if data.get(key) else None
            table.append({"状态":service_names[data["status"]],"文件":data.get("source_file"),"完成轮次":data["runs"],
                          "间隔秒":data.get("interval"),"连续失败":data["failures"],"错误类型":data.get("error")})
            table.append({"统计起点（世界时）":local_stamp("counted_since"),"重复跳过":data.get("skipped",0),
                          "累计检查失败":data.get("failed_checks",0),"恢复次数":data.get("recoveries",0)})
            table.append({"最近成功数据时点":data.get("as_of"),"上次决策":data.get("decision"),
                          "最近检查（世界时）":local_stamp("checked"),
                          "下次检查（世界时）":local_stamp("next")})
        if data.get("schema") == "evoquant.shadow-cycle/1":
            req, stages = data["request"], data["stages"]
            entry = data["arena"]["registration"]
            table.append({"市场":req["market"],"证券":req["instrument"],"时点":req["as_of"],
                          "周期分钟":req["horizon_minutes"],"来源":data["source"],"类型":data["dataset_kind"],
                          "总决策":{"paused":"暂停","retain_baseline":"保留基准","review_only":"仅供复核"}[data["decision"]]})
            labels = {"abstain":"弃权","shadow_only":"仅影子观察","paused":"已暂停","observing":"观察中",
                      "overlap":"样本重叠","recorded":"已登记","retain_baseline":"保留基准","review_only":"仅供复核",
                      "completed":"已完成","no_budget":"预算为零"}
            table.append({"研究":labels[stages["study"]],"监控":labels[stages["monitor"]],
                          "登记":labels[stages["registration"]],"竞技场":labels[stages["arena"]],
                          "复盘实验":data["history"]["included"],"探索":labels[stages["lab"]],
                          "实际检验":data["lab"]["tested"] if data["lab"] else 0})
            table.append({"登记序号":entry["seq"],"监控序号":data["monitor"]["ledger"]["seq"],
                          "累计候选数":entry["total_trials"],"重叠实验":entry["overlaps"],
                          "决策原因":"、".join(data["reasons"])})
            hold = data["monitor"]["holdout"]
            table.append({"有效留出":hold["scored"],"留出总数":hold["count"],"概率误差":hold["brier"],
                          "基准概率误差":hold["baseline_brier"],"双成本合计基点":hold["sum_double_cost_bps"]})
            if data["lab"] and data["lab"]["rehearsal"]:
                run = data["lab"]["rehearsal"]
                table.append({"演练初始":run["initial"],"演练结束":run["final"],
                              "回滚时点":(run["rollback"] or {}).get("at")})
        if data.get("schema") in ("evoquant.public-history/1","evoquant.shadow-cycle/1") and data.get("diagnostics"):
            for h in data["diagnostics"]["horizons"]:
                table.append({"预测观察期":h["horizon"],"覆盖":h["covered"],"检验总数":h["holdout_count"],
                              "校准后概率误差":h["calibrated_brier"],"同样本基准":h["matched_baseline_brier"],
                              "诊断":{"review_only":"仅供复核","no_gain":"未优于基准",
                                    "insufficient_coverage":"覆盖不足"}[h["status"]]})
        if data.get("schema") in ("evoquant.public-history/1","evoquant.forward-replay/1","evoquant.shadow-cycle/1") and data.get("ensemble"):
            mixture = data["ensemble"]
            states = {"range":"区间","rising":"上行","falling":"下行","volatile":"高波动"}
            for route in mixture["horizons"]:
                table.append({"专家组合周期":route["horizon"],"末期状态":states[route["state"]],
                              "组合概率误差":route["brier"],"同期基准":route["baseline_brier"],
                              "模拟信号":route["signals"],"往返成本基点":mixture["round_trip_bps"],
                              "双成本模拟收益":percent(route["stressed_return"]),
                              "双成本最大回撤":percent(route["stressed_drawdown"]),
                              "同期被动持有双成本":percent(route["passive_stressed_return"]),
                              "结果":{"no_signals":"无信号","insufficient":"样本不足","review_only":"仅复核","retain_baseline":"保留基准"}[route["status"]]})
                if "gate_audit" in route:
                    audit = route["gate_audit"]
                    grid = audit["primary"]
                    table.append({"诊断周期":route["horizon"],"可评测":grid["count"],"状态样本不足":grid["sparse"],
                                  "未过概率下限":grid["below_floor"],"未过基准":grid["below_reference"],
                                  "最高有效估计":grid["max_supported"],"实际门槛":audit["threshold"],
                                  "其他起点有信号数":sum(bool(o["signal"]) for o in audit["alternatives"])})
        if data.get("schema") == "evoquant.shadow-lab/1":
            scope = data["scope"]
            names = {"baseline":"基准","direction":"方向","magnitude":"波幅","joint":"方向与波幅"}
            table.append({"市场":scope["market"],"证券":scope["instrument"],"周期分钟":scope["horizon_minutes"],
                          "来源":data["source"],"类型":data["dataset_kind"],"训练截止":data["trained_through"],
                          "候选预算":data["budget"],"实际检验":data["tested"]})
            for task in data["research_tasks"]:
                table.append({"研究任务":names[task["expert"]],"状态":task["status"],
                              "条件p值":task["conditional_p"],"Holm校正":task["holm_p"],
                              "原因":"、".join(task["reasons"])})
            run = data["rehearsal"]
            if run:
                change = run["rollback"] or {}
                table.append({"演练初始":names[run["initial"]],"演练结束":names[run["final"]],
                              "回滚时点":change.get("at"),"回滚原因":"、".join(change.get("reasons",[])),
                              "演练双成本合计基点":run["realized"]["double_cost_bps"],
                              "未回滚对照bps":run["without_rollback"]["double_cost_bps"]})
        if data.get("schema") == "evoquant.shadow-review/1":
            req = data["request"]
            table.append({"市场":req["market"],"证券":req["instrument"],"数据类型":data["dataset_kind"],
                          "截止":req["as_of"],"周期分钟":req["horizon_minutes"],"匹配实验":data["matched"],
                          "剔除重叠":data["overlap_excluded"],"纳入复盘":data["included"]})
            for key, count in data["decision_reasons"].items():
                table.append({"整体保留基准原因":key,"次数":count})
            for name,label in (("direction","方向"),("magnitude","波幅"),("joint","方向与波幅")):
                expert = data["experts"][name]
                table.append({"专家":label,"训练入选次数":expert["selected"],"未达标实验":expert["failed"],
                              "复核建议":"；".join(expert["review_checks"])})
                case = expert["latest_failure"]
                if case:
                    table.append({"专家":label,"最近反例编号":case["seq"],"留出截止":case["through"],
                                  "未通过项":"、".join(case["reasons"]),"留出概率误差":case["holdout"]["brier"],
                                  "基准概率误差":case["baseline"]["brier"],"双成本合计基点":case["holdout"]["double_cost_bps"]})
        if data.get("schema") in ("evoquant.shadow-arena/1", "evoquant.registered-arena/1"):
            names = {"baseline":"无条件基准","direction":"方向","magnitude":"波幅","joint":"方向与波幅"}
            frozen = data["frozen"]
            req = data["request"]
            table.append({"市场":req["market"],"证券":req["instrument"],"时点":req["as_of"],
                          "来源":data["source"],"数据类型":data["dataset_kind"],"周期分钟":req["horizon_minutes"],
                          "训练截止":frozen["trained_through"],"挑战者":names.get(frozen["challenger"],"无"),
                          "结论":"保留基准" if data["decision"] == "retain_baseline" else "仅供复核"})
            if "registration" in data:
                entry = data["registration"]
                table.append({"登记序号":entry["seq"],"登记时累计候选数":entry["total_trials"],
                              "重叠实验数":entry["overlaps"],"独立性":"未验证",
                              "留出起点（不含）":entry["bounds"][1],"留出终点":entry["bounds"][2]})
            for name, trial in data["trials"].items():
                hold = trial["holdout"]
                table.append({"专家":names[name],"训练概率误差":frozen["training"][name]["brier"],
                              "留出期数":hold["count"],"留出概率误差":hold["brier"],"信号数":hold["signals"],
                              "双成本合计基点":hold["double_cost_bps"],"近8期概率误差":trial["recent"]["brier"],
                              "回退次数":trial["fallbacks"],"未通过项":"、".join(trial["reasons"])})
            for reason in data["reasons"]:
                table.append({"保留基准原因":reason})
        if data.get("schema") in ("evoquant.financial-shadow/1", "evoquant.financial-shadow-monitor/1"):
            req, hold = data["request"], data["holdout"]
            pred = data["forecast"] or {}
            table.append({"市场":req["market"],"证券":req["instrument"],"时点":req["as_of"],
                          "来源":data["source"],"类型":data["dataset_kind"],"周期分钟":req["horizon_minutes"],
                          "研究状态":data["disposition"],"训练截止":data["trained_through"]})
            table.append({"上涨估计（未校准）":pred.get("p_up"),"条件均值bps":pred.get("mean_bps"),
                          "有效留出":hold["scored"],"留出总数":hold["count"],"概率误差":hold["brier"],
                          "基准概率误差":hold["baseline_brier"],"双成本信号合计bps":hold["sum_double_cost_bps"]})
            if "ledger" in data:
                event = data["ledger"]
                table.append({"跨会话状态":"已暂停" if event["paused_at"] is not None else "观察中",
                              "记录序号":event["seq"],"操作":event["action"],
                              "暂停原因":"、".join(event["pause_reasons"])})
            monitor = data.get("monitor")
            if monitor:
                recent = monitor["recent"]
                table.append({"近期监控":monitor["status"],"起始":monitor["from"],"截止":monitor["through"],
                              "近8期有效数":recent["scored"],"近期概率误差":recent["brier"],
                              "同期基准":recent["baseline_brier"],"近期双成本合计基点":recent["sum_double_cost_bps"]})
                for group in monitor["reliability"]:
                    table.append({"概率区间下限":group["lower"],"样本数":group["count"],
                                  "平均预测":group["mean_prediction"],"实际上涨比例":group["observed_up"]})
            for reason in data["reasons"]:
                table.append({"待研究原因":reason})
            for miss in hold["counterexamples"]:
                table.append({"反例时点":miss["at"],"状态":miss["state"],"双成本后bps":miss["stressed_bps"]})
        if data.get("schema") == "evoquant.financial-cognition/1":
            table.append({"证券":data["request"]["instrument"],"时点":data["request"]["as_of"],
                          "研究状态":data["disposition"],"路径":data["route"],"研究分数":data["research_score"],
                          "两倍成本假设后净边际bps":data["declared_double_cost_edge_bps"],
                          "概率已校准":False,"模型调用":data["model_calls"]})
            for family, proposal in data["experts"].items():
                table.append({"专家类别":family,"版本":proposal["version"],"分数":proposal["score"],
                              "依据":"、".join(proposal["evidence_ids"])})
            for reason in data["reasons"]:
                table.append({"待研究原因":reason})
            for path in data["declared_world_paths"]:
                table.append({"声明关联":" → ".join(path["nodes"]),"依据":"、".join(path["evidence_ids"])})
        if data.get("schema") == "evoquant.financial-cognition-sensitivity/1":
            for case in data["cases"]:
                table.append({"固定情景":case["case"],"研究状态":case["disposition"],
                              "原因":"、".join(case["reasons"]),"两倍成本假设后净边际bps":case["double_cost_edge_bps"]})
        if data.get("schema") == "evoquant.company-analysis/1":
            company=data["company"]
            table.append({"公司":company["name"],"证券":company["symbol"],"行业":company.get("industry"),
                          "业务":company.get("business_summary"),"财务口径":company.get("financial_scope"),"来源":company["source"],"截止":data["as_of"],
                          "财务距期末天":data["financial_age_days"],"行情年龄天":data["market_age_days"],
                          "来源认证":False})
            for k,m in data["metrics"].items():
                v=m["value"]
                display=percent(v) if m["unit"]=="ratio" else (None if v is None else f"{v:,.4g} {m['unit']}")
                table.append({"指标":m["label"],"数值":display,"状态":m["status"],"公式":m["formula"],"说明":m["detail"]})
            for r in data["financial_flags"]:
                table.append({"关注项":r["label"],"状态":r["status"],"值":r["value"]})
            current=data.get("current_quote_context")
            if current:
                row=current["status"]
                quote=row["quote"] or {}
                table.append({"研究上下文":"当前独立缓存报价","行情流":row["stream"],
                              "最新价":quote.get("last"),"源时点毫秒":quote.get("source_time_ms"),
                              "年龄毫秒":row["quote_age_ms"],"状态":row["status"],
                              "用途":"不回填历史估值，不自动调度"})
            context=data.get("research_context")
            if context:
                if context["selection"]:
                    item=context["selection"]
                    table.append({"研究上下文":"选股报告","独立日期":item["session"],"原报告类别":item["dataset_kind"],
                                  "匹配数":len(item["matches"]),"用途":"未复验，不混合评分"})
                    for r in item["matches"]:
                        table.append({"选股目标":r["target"],"策略":r["policy"],"排名":r["rank"],"原研究分数":r["research_score"]})
                if context["allocation"]:
                    item=context["allocation"]
                    table.append({"研究上下文":"配权报告","独立训练截止":item["training_cutoff"],
                                  "匹配数":len(item["matches"]),"用途":"未复验，不自动调度"})
                    for r in item["matches"]:
                        table.append({"资产":r["symbol"],"策略数":r["active_slots"],"现金投票":percent(r["cash_vote"]),
                                      "最大资产研究目标":percent(r["maximum_asset_target_if_all_votes_on"])})
        if data.get("schema") == "evoquant.local-quote-batch-result/1":
            for k,n in data["result_counts"].items():
                table.append({"接收状态":k,"条数":n,"批次总数":data["count"],
                              "可新鲜展示":data["fresh_for_display"],"网络请求":data["network_calls"]})
            for r in data.get("visible_statuses",[]):
                table.append({"行情流":r["stream"],"结果":r["last_result"],"新鲜度":r["status"],
                              "报价年龄毫秒":r["quote_age_ms"]})
        if data.get("schema") == "evoquant.retrospective-regimes/1":
            for stage,arms in data["outputs"].items():
                for arm,costs in arms.items():
                    for cost,r in costs.items():
                        m=r["summary"]
                        table.append({"阶段":stage,"策略":arm,"成本倍数":cost,"计划槽位":m["planned"],"闭合":m["closed"],
                                      "已平仓盈利率":percent(m["closed_win_rate"]),"净收益":percent(m["mean_all_net_fraction"]),
                                      "未知":m["unresolved"],"计划覆盖":percent(m["qualified_fraction"]),
                                      "冻结候选":data["frozen_candidate"]==arm})
        if data.get("schema") in ("evoquant.retrospective-mainboard-audit/1","evoquant.retrospective-mainboard-replay/1"):
            audit = data["audit"] if data["schema"]=="evoquant.retrospective-mainboard-replay/1" else data
            table.append({"声明样本数":len(audit["symbols"]),"应有记录":audit["expected_rows"],
                          "观察记录":audit["observed_rows"],"缺失":len(audit["missing_rows"]),
                          "普通价格带/连续性未证":len(audit["unverified_band_or_continuity"]),
                          "历史可得性认证":"否","全市场认证":"否"})
            for arm,costs in data.get("outputs",{}).items():
                for cost,r in costs.items():
                    m=r["summary"]
                    table.append({"策略":arm,"倍数成本":cost,"计划周期":m["planned"],"已平仓":m["closed"],
                                  "净盈利胜率":percent(m["closed_win_rate"]),"计划胜率下界":percent(m["planned_win_lower"]),
                                  "平均全部周期净收益":percent(m["mean_all_net_fraction"]),"未结算":m["unresolved"],
                                  "证据":"非PIT小样本"})
        if data.get("schema") in ("evoquant.market-batch-audit/1","evoquant.market-batch-import/1"):
            audit = data["audit"] if data["schema"]=="evoquant.market-batch-import/1" else data
            for r in audit["daily_coverage"]:
                table.append({"日期":r["session"],"缺整日数据":r.get("missing_capture",False),
                              "声明应有":r.get("expected"),"实际观察":r.get("observed"),
                              "缺失或迟到":r.get("missing_or_late")})
            for r in audit["nonoverlapping_window_plan"]:
                table.append({"窗口起点":r["start"],"窗口终点":r["end"],"交易日数":len(r["sessions"]),
                              "档案完整":r["complete_capture"],"每日覆盖阈值":r["daily_coverage_threshold_met"],
                              "可研究长度":r["scan_length_eligible"]})
        if data.get("schema") == "evoquant.ashare-execution-model/1":
            for key,rank in data["latest_shadow_rankings"].items():
                for i,c in enumerate(rank["selected"],1):
                    table.append({"模型":key,"排名":i,"代码":c["symbol"],"板块":c["sector"],"研究评分":c["score"],
                                  "可闭合评分（非概率）":c["fill_score_uncalibrated"],
                                  "盈利评分（非概率）":c["conditional_win_score_uncalibrated"],
                                  "条件净收益估计":percent(c["conditional_net_estimate"])})
            for stage,models in data["summary"].items():
                for key,r in models.items():
                    for cost,m in r["costs"].items():
                        table.append({"阶段":stage,"模型":key,"成本倍数":cost,"计划数":r["planned"],
                                      "已平仓胜率":percent(m["win_rate"]),"计划胜率下界":percent(m["planned_win_lower"]),
                                      "净收益":percent(m["mean_all_cohort_net_return"]),"空仓":m["intentional_cash"],
                                      "未成交":m["no_fill"],"未结算":m["unresolved_slots"]})
        if data.get("schema") == "evoquant.ashare-selection/1":
            labels = {"limit_touch":"盘中触板","limit_close":"收盘封板","intraday_ge5":"盘中+5%","close_ge5":"收盘+5%"}
            policies = {"baseline":"原排名","diversified":"板块分散","balanced":"风险均衡","regime":"广度联动"}
            for t,group in data["latest_shadow_rankings"].items():
                for p,rank in group.items():
                    for i,c in enumerate(rank["selected"],1):
                        table.append({"目标":labels[t],"策略":policies[p],"排名":i,"代码":c["symbol"],"板块":c["sector"],
                                      "研究分数（非概率）":c["score"],"板块上涨占比":percent(c["sector_breadth"]),
                                      "量比":c["volume_ratio"],"风险扣分":c["risk_penalty"],"入选校准策略":data["chosen"][t]==p,
                                      "独立留出门禁":data["research_gates"][t]})
            for stage,targets in data["summary"].items():
                for t,group in targets.items():
                    for p,r in group.items():
                        for cost,m in r["costs"].items():
                            table.append({"阶段":stage,"目标":labels[t],"策略":policies[p],"成本倍数":cost,
                                          "计划数":r["planned"],"事件命中下界":percent(r["hit_lower"]),
                                          "已平仓胜率":percent(m["win_rate"]),"净收益":percent(m["mean_all_cohort_net_return"]),
                                          "空仓数":m["intentional_cash"],"未结算":m["unresolved_slots"]})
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
        if data.get("schema") == "evoquant.evolution-journal/1":
            archive_input = data.get("archive_input")
            if archive_input:
                table.append(
                    {
                        "归档范围": archive_input["dataset_kind"],
                        "数据截至": archive_input["as_of"],
                        "前收锚点": archive_input["anchor"],
                        "有效日线": archive_input["learning_sessions"],
                    }
                )
            table.append(
                {
                    "状态": "等待新增成熟日线"
                    if data["status"] == "waiting_for_mature_sessions"
                    else "本地轮次额度已到上限",
                    "剩余日线": data["remaining_sessions"],
                    "已完成轮次": data["completed_generations"],
                    "冻结截止": data["pending_cutoff"],
                    "下一候选": data["pending_challenger"]["expression"] if data["pending_challenger"] else "空仓",
                }
            )
            for i, f in enumerate(data["folds"], 1):
                table.append(
                    {
                        "轮次": i,
                        "训练截至": f["train_through"],
                        "验证截至": f["evaluate_through"],
                        "研究决策": f["decision"],
                        "冻结后实际时间段": "是" if f["sessions_after_freeze_clock"] else "否（历史回放）",
                    }
                )
            feedback = data.get("cgk_feedback")
            if feedback:
                if feedback.get("status") == "unavailable":
                    table.append({"CGK 训练反馈": "未完成", "原因": feedback["error"], "研究结果独立保留": True})
                else:
                    table.append(
                        {
                            "CGK 训练反馈": "回执完整" if feedback["complete"] else "可继续续接",
                            "本次新增回执": feedback["new_gate_receipts"],
                            "回执数量": sum(x["recorded_gate_receipts"] for x in feedback["records"]),
                            "未传入验证数据": not feedback["heldout_results_ingested"],
                            "额外模型调用": feedback["model_calls"],
                        }
                    )
                    labels = {"no_fills": "无成交", "risk_stopped": "风控停止", "negative_net_return": "负收益"}
                    for key, label in labels.items():
                        table.append(
                            {
                                "训练门限": label,
                                "观察数": feedback["known_training_failure_counts"][key],
                                "已记录": feedback["recorded_training_failure_counts"][key],
                            }
                        )
        if data.get("schema") == "evoquant.strategy-evolution/1":
            labels = {
                "adopt_research_challenger": "采纳研究挑战者",
                "retain_research_incumbent": "保留旧研究策略",
                "rollback_to_cash": "回退空仓",
            }
            for i, fold in enumerate(data["folds"], 1):
                c = fold["challenger"]
                table.append(
                    {
                        "轮次": i,
                        "训练截至": fold["train_through"],
                        "验证截至": fold["evaluate_through"],
                        "候选": c["expression"] if c else "空仓",
                        "双成本模拟收益": percent(fold["challenger_metrics"]["double_cost"]["net_return"]),
                        "研究决策": labels[fold["decision"]],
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
    elif isinstance(data, dict) and data.get("schema") == "evoquant.desktop-task-history/1":
        table = [
            {"任务": t["title"], "开始（UTC）": t["started_at"], "完成（UTC）": t["finished_at"],
             "状态": t["status"], "说明": t["detail"], "报告标识": t["run"]}
            for t in data["tasks"]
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
    columns = list(dict.fromkeys(k for row in table if isinstance(row, dict) for k in row))[:80]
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
    output = {"data": summary, "rows": rows, "columns": columns, "truncated": truncated, "curves": verified_curve_series(value)}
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
