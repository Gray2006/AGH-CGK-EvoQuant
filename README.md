<div align="center">

# <img src="assets/brand/project-icon.png" width="24" height="24" alt="" /> EvoQuant

**让量化研究从一次回测，走向可复现、可验证的持续策略学习。**

A lightweight, model-optional Python framework for quantitative research, verifiable strategy evolution, and offline market simulation.

<sub>量化演化核心 · Research. Verify. Evolve.</sub>

[![EvoQuant Research](assets/brand/evoquant-badge.svg)](docs/VALIDATION.md)
[![Latest release](https://img.shields.io/github/v/release/Gray2006/AGH-CGK-EvoQuant)](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/latest)
[![CI](https://github.com/Gray2006/AGH-CGK-EvoQuant/actions/workflows/ci.yml/badge.svg)](https://github.com/Gray2006/AGH-CGK-EvoQuant/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)

[核心能力](#核心能力) · [桌面工作台](#桌面工作台) · [手机与在线研究](#手机与在线研究) · [快速开始](#快速开始) · [CGK 策略学习](#接入-cgk) · [滚动验证](#滚动样本外与成本压力) · [多市场适配](#多市场统一契约) · [跨市场研究](#跨市场迁移研究) · [架构](#架构) · [更新记录](CHANGELOG.md) · [正式版本](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases)

</div>

**EvoQuant 是跨市场量化研究与策略演化框架。** 把数据、回测、风险约束、样本外验证和长期策略实验连接起来。核心独立运行，[CGK](https://github.com/Gray2006/AGH-CGK) 是可选的经验学习模块，不需要大模型、智能体或 API 密钥才能进行基础离线研究。

[A 股每日盘前、盘后出票与盘中预警](docs/MARKET_SCAN.md)

[多标的交易与资金调度（含 A 股）](docs/MARKET_BASKET.md)

> **研究与模拟。** [OKX VPS 快连](docs/OKX_TRADING.md) 仅支持模拟盘；实盘入口保留但未开放，不连接真实账户或发送真实订单。

**[下载 Windows 安装版](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/EvoQuant-0.15.0-setup-x64.exe)** · [每日模拟与资金调度](docs/DAILY_FUND.md) · [服务器离线包](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/EvoQuant-0.15.0-vps.zip)

**[下载 Windows x64 便携版](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/EvoQuant-0.15.0-windows-x64.zip)** · [下载核心 Wheel](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/agh_cgk_evoquant-0.15.0-py3-none-any.whl) · [正式版本](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/latest)

## 核心能力

> **固定数据 → 确定性回测 → 风险约束 → 样本外复验 → 保留或淘汰策略**

与只有一次回测结果的工具相比，EvoQuant 将研究输入、执行成本、风险和候选验证一起保存，便于独立复验与持续学习。

- **数据来源与时序可核查**：本地行情快照绑定摘要和可用时间；信号最早在下一交易记录开盘执行，减少未来数据混入。[历史数据](#授权历史日线导入)
- **统一多市场研究契约**：A 股、港股、美股、数字资产的步长、价格、费用、资金释放等规则单独声明，共用回测引擎。当前示例市场规则是离线模拟，非全部交易所真实适配。[多市场契约](#多市场统一契约)
- **风险和成本先于收益筛选**：确定性模拟现金、持仓、手续费、滑点、停牌和订单拒绝；比较现金、固定策略与趋势对照。[滚动验证](#滚动样本外与成本压力)
- **跨市场迁移与独立复验**：先固定训练、保留区和成本压力，再比较候选在未来窗口或未参与选择的市场；无合格候选不强行推荐。[跨市场研究](#跨市场迁移研究)
- **CGK 策略演化（可选）**：版本化训练证据、主动挑选未测参数点、预算与断点恢复、候选冻结和独立复验，不让模型直接控制成交与风控。[CGK 接入](#接入-cgk)
- **实时行情与持久模拟**：可选公开 OKX 现货只读报价、数据健康状态、独立 SQLite 模拟账本及逐日历史对账。[实时行情](docs/LIVE_DATA.md) · [历史模拟](docs/HISTORY_PAPER.md)
- **可验证策略工坊**：白名单多指标结构自动生成、训练区选参、参数平台稳健性、样本外双成本比较及外部首次结果承诺。[策略研究](docs/STRATEGY_DSL.md)
- **模拟托管与研究** [组合模拟托管及策略迭代](docs/MANAGED_PORTFOLIO.md) · [全市场扫描](docs/MARKET_SCAN.md) · [数据归档](docs/MARKET_ARCHIVE.md) · [移动预览](docs/MOBILE.md) · [独立审计](docs/MANAGED_SESSION_AUDIT.md)
- **多维评估** [VPS 只读接口与使用说明](docs/VPS_FEED.md) · 公司财务、新闻、政策、行业、宏观与地缘事件，支持按时间复盘、定时探索与模拟推进。
- **VPS 多时段参考与复盘**：现货时序分窗、冻结参数和固定基准、合法本地原始页面校验、按订单来源/模块/标的/周归因，未知来源不猜测。[VPS 研究](docs/VPS_REFERENCE.md)
- **合约离线研究**：线性 USDT 多空、横截面因子、ATR 风险预算、保证金与资金费、费用归因、训练冻结和独立影子账本；可选 CGK 记录训练门禁。[合约研究](docs/DERIVATIVES.md)
- **多策略、多资产组合**：同币种共享现金、动态权重与再平衡、组合级风控，训练挖掘结果经复验自动组配并锁定样本外。[组合研究](docs/PORTFOLIO.md) · [冻结组合](docs/PORTFOLIO_COMPOSE.md)
- **训练诊断与数据审查**：多资产来源审查、显式账户资金流对账、CGK 人工训练门限学习记录；风险与证据缺失明确区分，不将复验当收益证明。[数据审查](docs/MULTIASSET_DATA_QUALITY.md) · [账户对账](docs/VPS_ACCOUNT_RECONCILIATION.md) · [训练诊断](docs/FACTOR_GATE_DIAGNOSTICS.md)
- **全市场扫描与板块联动**：主板/市场名单覆盖检查、时点行情与板块横截面因子、四类独立目标排名；校准不足不输出概率。逐日源数据归档、快照哈希与可重放验证。[行情归档](docs/MARKET_ARCHIVE.md)
- **交易与空仓决策学习**：训练与留出隔离，比较持有期限及双倍费用，保留失败实验与 CGK 训练回执。[决策学习](docs/DECISION_LEARNING.md)
- **共享在线研究终端（可选）**：电脑和手机通过同一受认证后端运行 多项受控研究任务，断开后服务器继续、报告共享且可复验；A 股公开分钟快照有明确时效。非完整桌面功能或公网托管。[在线使用说明](docs/ONLINE_GATEWAY.md)
- **金融认知核心（研究初版）**：时点证据、数值专家仲裁、独立风险门、慢路研究接口和到期反馈；支持公司分析、策略配权与固定敏感度研究，尚未训练专业模型。[总体研发方案](docs/FINANCIAL_COGNITION_PLAN.md) · [核心使用说明](docs/FINANCIAL_COGNITION.md)
- **完整可复现的桌面研究**：净值、回撤、费用、逐笔模拟订单、运行清单与离线复验同屏查看。[桌面工作台](#桌面工作台)

> **正式版验证范围：** [v0.15.0 发行验收与限制](docs/releases/v0.15.0.md)。真实历史文件可经快照复核；示例及策略对照不证明盈利能力。实时只读行情、持久模拟账本、策略工坊、CGK 有界主动探索、多因子结构挖掘、组合研究、独立外部首次结果承诺与线性永续合约离线研究、独立多时段留出、VPS 多维研究门槛及可中断恢复的本地批任务均已纳入当前版本。

## 桌面工作台

**EvoQuant**（简称 **EVO**）是产品正式名称。桌面端称为 **EVO Desktop**，旧版文档中的 Studio 2 指同一工作台。仓库名、Python 包名、命令和工作区路径保持兼容。

| 模块 | 用途 |
|---|---|
| EVO Core | 金融认知与证据评估 |
| EVO Evolution | 策略学习、模型对照与演化 |
| EVO Control | 统一调度和任务管理 |
| EVO Server | VPS 常驻模拟研究服务 |

EVO Desktop 中文桌面工作台采用单窗口、六大主入口与十五个按需展开的子工具。行情、回测、风险约束、组合配置、策略工坊、VPS 复盘和 CGK 研究按需展示，避免功能堆叠。多个受控本地操作；自动更新与公开行情轮询需主动开启。原版 Tk 程序与设计稿完整保留，部分低频原版报告功能可通过设置页明确打开原版。核心命令行仍可独立使用。详见[工作台操作与回滚](docs/STUDIO2_PREVIEW.md)。

```bash
python -m pip install -e ".[studio]"
python -m evoquant.studio2
```

Windows 用户可直接[下载 portable ZIP](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/EvoQuant-0.15.0-windows-x64.zip)，完整解压并打开 EvoQuant.exe，无需安装 Python（需要 Windows Edge WebView2 Runtime）。[桌面使用说明](docs/DESKTOP.md)。

## 手机与在线研究

同一私有后端支持桌面浏览器和手机尺寸界面，无需手机承担完整计算。连接需本人令牌；任务提交后关闭页面不会中止服务器计算，重连可查同一报告。服务器必须保持运行，未自动部署公网或连接券商。

```bash
python -m pip install "agh-cgk-evoquant[online,cgk] @ git+https://github.com/Gray2006/AGH-CGK-EvoQuant.git@v0.15.0"
python -m evoquant online-init --workspace evo-online-workspace
python -m evoquant online-serve --workspace evo-online-workspace --enable-sina
```

先在服务器本机浏览器打开 `http://127.0.0.1:8765`，从私有工作区读取本人令牌。手机跨设备访问需自己配置可信 HTTPS 和私有网络，[在线操作与安全边界](docs/ONLINE_GATEWAY.md)。仅需要离线手机报告浏览时，使用 [Mobile 查看器](docs/MOBILE.md)；Android APK 源码为独立测试预览，未验收真机、不是正式 APK 发行。

## 实时行情及数据健康

可选公开 OKX 现货快照、A 股单票分钟源与四市场授权本地报价，独立时效标注、持久缓存、失效降级及速率约束，原生工作台可按可见状态刷新，在线版 A 股分钟源单独显式开启；不等于全市场逐笔实时订阅。无账户或交易通道。[实时行情与数据边界](docs/LIVE_DATA.md)。

## 历史行情驱动的研究闭环

从已核验的冻结行情推导因果信号、确定性模拟成交，逐会话将成交投影至绑定持久账本并独立对账；支持断点继续、严格输入绑定和模型零调用。[历史模拟与实际样本复验](docs/HISTORY_PAPER.md)。

## 持久模拟账户

在原生桌面或命令行使用独立本地 SQLite 模拟账本，支持多标的共享现金、原子事件导入、跨进程恢复、幂等重试和完整重放核验。详见[模拟账户与事件协议](docs/PAPER_JOURNAL.md)。EVO Desktop 通过受控本地接口使用独立持久模拟账本；不连接真实账户。

## 快速开始

Windows 压缩包内的 Studio.html 是独立的四市场交互预览。打开后在左下角点击「检查更新」。正式客户端 EvoQuant.exe 默认启动 EVO Desktop，设置页可查询更新并明确打开原版 Tk 工作台；工作台展示已复验模拟报告和会话任务，空白状态不会编造行情或余额。详见[版本说明](docs/releases/v0.15.0.md)。

Python 3.11+；核心无额外运行依赖，也不需要 Git 或模型。 **[下载核心 Wheel](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/agh_cgk_evoquant-0.15.0-py3-none-any.whl)**，进入下载文件所在目录：

```bash
python -m pip install --no-index ./agh_cgk_evoquant-0.15.0-py3-none-any.whl
python -m evoquant --version
python -m evoquant demo --offline --out runs/v0150-demo
python -m evoquant replay runs/v0150-demo/manifest.json
```

[源码包](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/download/v0.15.0/agh_cgk_evoquant-0.15.0.tar.gz) · [全部发行文件与 SHA-256](https://github.com/Gray2006/AGH-CGK-EvoQuant/releases/tag/v0.15.0)。Wheel 下载后，以上核心安装与演示均可离线进行。

也可从固定 Git 标签安装（需 Git 和首次联网安装）：

```bash
python -m pip install "git+https://github.com/Gray2006/AGH-CGK-EvoQuant.git@v0.15.0"
```

如需开发测试和完整源码，可执行 `git clone --branch v0.15.0 https://github.com/Gray2006/AGH-CGK-EvoQuant.git` 后进入该目录。

打开 `runs/v0150-demo/report.html` 查看模拟报告。示例使用 240 条**人工生成**行情，不是真实证券数据。JSON 保存全部账本和订单。输出目录须为新目录；旧开发候选的报告与数据库保留在原版本，不静默迁移。正式 v0.1.0 的已验证回测/市场报告和冻结学习账本可在 v0.15.0 按同一契约复验或续接；旧版数据不改写。

导入自有数据：

```csv
date,open,close,volume,tradable
2020-01-02,10.00,10.20,100000,1
2020-01-03,10.20,10.20,0,0
2020-01-06,10.10,10.30,100000,1
```

```bash
python -m evoquant backtest --csv market.csv --out runs/my-study --lookback 20
```

一份文件仅包含同一标的、单币种、升序日线。日期是用户提供的交易记录，程序不补造交易日；
`tradable` 为开盘已知可交易状态，停牌记录需零量并沿用前收盘价。
未支持拆股、分红、复权、涨跌停、税费规则及真实流动性，**不要使用包含未处理公司行为的数据推断实盘表现**。

## 接入 CGK

这一步是可选增强，需要 Git 与联网获取固定依赖；不是核心离线安装的必要步骤。

```bash
python -m pip install "agh-cgk-evoquant[cgk] @ git+https://github.com/Gray2006/AGH-CGK-EvoQuant.git@v0.15.0"
python -m evoquant research --db runs/v070-research.sqlite --budget 2
python -m evoquant research --db runs/v070-research.sqlite --budget 2
python -m evoquant research --db runs/v070-research.sqlite --budget 0
```

使用固定 CGK 1.4.0 源码版本（兼容已验证的 1.2.0、1.3.0）的 `TaskLedger` 与 `Design`，真实本地 SQLite 实验，
前两次分别预算两项训练回测，最终查询不重复计算。训练区按净收益和风险筛选候选；
后 40% 保留区在候选冻结后才计算。保留区从现金重新开始并独立预热，不跨区持仓。
布尔判分只用于 CGK 记录与对照，完整连续指标保留在宿主日志。
这是基础研究实验，不是统计显著性验证或 CGK 自动生成金融策略。

### 验证与失效监测

候选通过首次保留区后，还可用全新的八个不重叠时序窗口做两轮 CGK 配对验收，
再在后续窗口监测退化。数据、窗口边界、策略版本与判分门槛在开始前固定，
记录每个窗口的真实模拟指标，并支持从训练选择、首次保留区到后续窗口的完整重新计算。

```bash
python -m evoquant validate --db runs/v070-research.sqlite --demo-fixture --budget-windows 4
python -m evoquant validate --db runs/v070-research.sqlite --demo-fixture --budget-windows 4
python -m evoquant validate --db runs/v070-research.sqlite --demo-fixture --budget-windows 2
python -m evoquant validate --db runs/v070-research.sqlite --demo-fixture --budget-windows 0 --audit-existing
```

该人工回归夹具**故意构建先通过、后退化的场景**，验证实际 CGK 投票、暂停及回滚机制，
不用于评估策略盈利能力。真实数据可改用 `--study-csv`、`--review-csv`、`--monitor-csv`；
三份数据严格按照时间顺序分离。系统拒绝替换冻结后的输入或重复窗口，旧策略仅作为待复验的参考。


## 滚动样本外与成本压力

默认核心也支持无 CGK 的扩展训练窗口：只在各折训练区选择策略，
隔开至少一个交易记录，测试范围互不重叠。每折从现金重新开始，
比较固定趋势、候选、现金、目标仓位持有，并在同一窗口将手续费和滑点加倍重新模拟。

```bash
python -m evoquant walkforward --out runs/rolling.json
python -m evoquant verify-walkforward runs/rolling.json
```

可指定 `--csv` 自有日线，用 `--min-train`、`--test-size`、`--gap` 固定计划。
Python 接口允许授权的本地工具提供拆分边界，EVO 独立检查时序、隔离期和重复窗口。
导出的对照收益序列可交给独立本地统计验证器；不自动导入第三方策略、不连接交易账户。
窗口统计是描述性研究，不构成真实市场或显著性验证。

## 多市场统一契约

市场、标的、币种、规则版本、有效期和输入数据摘要绑定成独立身份，未声明的执行规则直接拒绝。
同一回测引擎现可按不同资产数量步长（含小数）、价格步长、双边不同费率、最低名义成交值、
每时段可买/可卖、价格带和卖出资金可用延迟执行离线模拟；同一滚动研究接口也遵循这些约束。

```bash
python -m evoquant market-demo --out runs/markets --sessions 240
python -m evoquant market-walkforward --profile runs/markets/CN_A/profile.json --csv runs/markets/CN_A/market.csv --out runs/market-study.json --initial-cash 1000000
python -m evoquant verify-market-walkforward runs/market-study.json --profile runs/markets/CN_A/profile.json --csv runs/markets/CN_A/market.csv
```

生成的四个市场夹具全部为**人工规则差异测试**，不是已核实的交易所费率、交易日历或真实行情。
实际使用需提供有权使用的本地 CSV 和明确版本化的规则配置；上述现货/权益适配器未支持公司行为、期货、杠杆或日内；另有独立的 [USDT 线性永续合约离线研究](docs/DERIVATIVES.md)，不支持真实交易。
[数据契约与适用范围](docs/VALIDATION.md#多市场数据与规则契约)

## 跨市场迁移研究

通过同一 UTC 截止时点冻结四类市场的历史，轮流保留一个市场作为未参与迁移选择的目标。
只在其余三个市场的训练记录中选择候选，目标市场本地校准仅作为单独对照；
同时重跑固定基准、现金与双倍成本。没有合格候选时不强行推荐，独立目标失效则直接拒绝。

```bash
python -m evoquant transfer-demo --out runs/transfer-demo
python -m evoquant verify-transfer runs/transfer-demo/report.json --manifest runs/transfer-demo/study.json
```

可选 CGK 仅记录复验过的同业训练证据，不吸收目标保留区作为训练结果：

```bash
python -m evoquant transfer-learn --manifest runs/transfer-demo/study.json --report runs/transfer-demo/report.json --db runs/transfer-learning.sqlite
```

当前验证使用四条不同人工价格路径，不说明真实市场策略有效或统计独立。
[交易规则来源与待验边界](docs/MARKET_RULE_SOURCES.md)

## 架构

```mermaid
flowchart LR
  A[本地行情快照] --> B[确定性事件回测]
  B --> C[现金与持仓账本]
  C --> D[风险约束与模拟结果]
  D --> E[净值报告和可重放清单]
  D --> F[可选 CGK 实验记忆]
  F --> G[有限候选与独立验证]
  G --> B
```

风险与成交逻辑由确定性代码控制，CGK 无券商凭据和交易权限。
本节的研究命令仅供离线模拟。交易入口见 [VPS 快连](docs/OKX_TRADING.md)。

## 文档与测试

- [研发策划](docs/PROJECT_PLAN.md)
- [版本与历史变更](CHANGELOG.md) · [当前发行验收与限制](docs/releases/v0.15.0.md)
- [验证方式、数据契约与适用范围](docs/VALIDATION.md)
- [CGK 通用任务接口](https://github.com/Gray2006/AGH-CGK/blob/v1.2.0/docs/general-tasks.md)

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check .
```

项目的开源许可证尚待确定；公开仓库目前不代表已授予第三方使用许可。

## 授权历史日线导入

将有权使用的未复权日线转换为 UTF-8 CSV。每份文件对应一个标的和一个有效期内的市场规则文件。沿用 `market-backtest` 的列，在末尾追加最高价、最低价和该版本数据最早可用时间。列顺序如下。

```csv
market,instrument,currency,date,open_at,close_at,open,close,volume,tradable,buy_allowed,sell_allowed,band_state,lower_price,upper_price,high,low,available_at
```

```bash
python -m evoquant history-import --csv daily.csv --profile profile.json \
  --source vendor-dataset-revision --as-of 2025-01-01T00:00:00Z --cache runs/history
# 将返回的 folder 路径赋给 SNAP
python -m evoquant verify-history "$SNAP"
python -m evoquant market-backtest --profile "$SNAP/profile.json" --csv "$SNAP/market.csv" --out runs/history-report.json
```

- 来源标签填写供应商、数据集和版本，勿包含密钥。时间均为 UTC 秒。每条记录须在收盘后或收盘时可用，且不晚于指定截止时间。前一条记录必须在下一次开盘前可用。违反条件会拒绝整份文件。
- 缓存目录由清单 SHA-256 命名。相同输入复用并复核，损坏时拒绝覆盖。原始 OHLCV 保存在 history.csv，回测读取 market.csv，最高价、最低价不参与撮合。
- Python 数据源可实现 evoquant.history.HistorySource 的 label 和 read()，向 import_history 提供同一格式的字节流。
- 当前支持本地导入。数据授权、实际发布时间、交易日完整性、开盘时已知的交易限制及公司行为仍须由数据提供方和研究者核实。示例市场规则仅供模拟。回测不会自动处理拆股或分红。

### AAPL 真实历史样本与离线复核

仅显式运行 `history-sample` 且本地缺少原始文件时，命令会下载 [Plotly 的 AAPL CSV](https://raw.githubusercontent.com/plotly/datasets/master/finance-charts-apple.csv)。先校验内置 SHA-256，再缓存原文件。加上 `--offline` 禁止下载。校验失败时请检查来源版本和缓存，命令不会覆盖损坏的数据。

```bash
python -m evoquant history-sample --cache runs/aapl
SNAP=$(python -m evoquant history-sample --cache runs/aapl --offline | python -c 'import json,sys; print(json.load(sys.stdin)["folder"])')
python -m evoquant verify-history "$SNAP"
python -m evoquant market-backtest --profile "$SNAP/profile.json" --csv "$SNAP/market.csv" --out runs/aapl/report.json
python -m evoquant verify-market runs/aapl/report.json --profile "$SNAP/profile.json" --csv "$SNAP/market.csv"
```

样本限定 2015-03-02 至 2015-04-30 的 43 个美股常规交易日，处理夏令时和耶稣受难日休市。使用原始 OHLC 列，忽略调整收盘价和衍生指标，将浮点尾差归整到美分。只模拟双向可交易、无开盘价格带、每笔 1 美元费用和 T+3 资金释放。假设收盘一小时后可用，截止时间仅用于模拟。该历史文件不能证明当时可获得的数据版本，不能据此认定策略有效或已完成公司行为处理。

### 独立日历复核（四市场通用）

在 `verify-history "$SNAP"` 后添加 `--calendar sessions.csv`。提供相同标的、相同区间的独立交易日表，列头为 `market,instrument,currency,date,open_at,close_at`。每个交易日一行，按日期递增，含停牌记录，不含休市日。时间按 UTC 秒填写，提前收市使用实际时间。逐行核对失败时返回非零退出码，成功时输出日历 SHA-256 和快照 ID。未提供日历时仅复核快照自身。

## 安全策略表达式与参数研究

新增白名单表达式、SMA/EMA/动量/RSI/波动率及滞后指标，所有指标全预热后才生成目标，下一开盘由原确定性引擎执行。参数网格只在训练前缀选参，独立样本外和双倍成本复验，零成交或风控失败不能入选。支持桌面「10 策略工坊」和命令行，报告可完整重放。既有正式版报告契约不变。参数平台要求所有紧邻参数同时通过训练及双成本风控，独立样本外配对趋势对照，样本不足不作统计推断。详见[策略工坊与验证边界](docs/STRATEGY_DSL.md)。

## 多因子与 CGK 主动探索

在策略工坊预先声明多因子候选族，按训练结果竞争选择，固定样本外复验。可选 CGK 在白名单范围主动选择未测参数点、预算化断点恢复、完整审计后冻结候选。外部验证仅在明确的独立抽样假设下输出条件符号检验及 Holm 校正；一般时序数据保持描述性结果。无自动部署。[完整使用与验证边界](docs/STRATEGY_DSL.md)。

## 自动策略挖掘与组合配置

因子语法在白名单约束内生成新表达式，训练分块、双倍成本和全候选回执可复算。多资产组合支持同币种共享资金、固定/活跃票/逆波动率/收缩协方差启发式配置、动态再平衡与组合级回撤。训练挖掘结果可自动选取不同结构袖套并绑定固定样本外面板；本地预登记与首次结果回执防止在同一承诺中换样本，不等于外部独立认证。[结构挖掘](docs/FACTOR_MINING.md) · [组合配置](docs/PORTFOLIO.md) · [冻结闭环](docs/PORTFOLIO_COMPOSE.md) · [外部承诺](docs/EXTERNAL_COMMITMENT.md)。

## 数字资产合约离线研究

可运行人工同步小时行情或导入明确时间、来源版本、面值与资金费的授权数据；横截面排名、波动率风险预算、下一开盘多空模拟、标的归因、训练固定选择与双成本留出复验。独立影子账本逐事件对账。单标的暂停只拦入场，受限退出如实记录。不是实盘引擎。[完整契约与限制](docs/DERIVATIVES.md)。

## VPS 参考与多时段验证

集成 VPS 纯离线因子、固定训练与多段现货留出研究、原始历史页面本地摘要核验、模块/标的/周成交归因。原合约引擎新增多段现金重置与双成本压力，原有单段报告保持兼容。参考模块不导入交易网关或模型，不联网抓取账户数据；使用合法本地输入或人工演示。[VPS 研究](docs/VPS_REFERENCE.md) · [合约多段留出](docs/DERIVATIVES.md)。

模拟研究的历史检验、证据问答与状态同步见 [研发预览说明](docs/RESEARCH_PREVIEW.md)。
