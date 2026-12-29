# 安全策略工坊：可验证表达式与训练参数研究

本功能自 v0.3.0 起交付，原 v0.2.1 回测、历史报告及重放契约不变。它是离线研究接口，不连接订单或真实资金账户，不预测盈利。模型或 CGK 可以在宿主授权范围内提供声明式候选，宿主仍负责数据、候选边界及独立验证；本实现不自动调用模型。

## 自定义表达式

用 UTF-8 JSON 保存一份策略，例如 `strategy.json`：

```json
{
  "schema": "evoquant.expression/1",
  "expression": "close > sma(p_period) and momentum(5) > 0",
  "parameters": {"p_period": 10}
}
```

表达式返回布尔值，含义是目标持有（long）或现金（cash），不是买卖订单。已有确定性引擎负责下一开盘执行、持仓、手续费、滑点、参与率、风险停止以及已声明市场规则。全部指标都只读已经完成的收盘数据。所有分支共同满足最大预热期后才会计算信号；缺失/未预热永不因 `not` 或 `or` 变成入场。首个信号只能在后一条记录的开盘执行；没有可执行的预热后信号时报告明确标记 insufficient_warmup_for_execution。声明式市场收盘时间不是独立供应商实际可用时间证据；历史源的实际发布时间和交易日历须另行核对。

| 表达式 | 定义 |
| --- | --- |
| `close` | 当前最近完成的收盘 |
| `sma(n)` | 最近 n 个收盘简单均值 |
| `ema(n)` | 最近 n 个收盘、用窗口首价初始化，权重 2/(n+1)，不是无限历史 EMA |
| `lag(n)` | n 条记录以前的收盘 |
| `momentum(n)` | 当前收盘 / n 条以前收盘 − 1 |
| `rsi(n)` | 最近 n 个价差的涨幅和 / 涨跌绝对和 × 100；平盘为 50，非 Wilder 指标 |
| `volatility(n)` | 最近 n 个简单收益率的总体标准差，未年化 |

只支持表内单参数指标、直接数值比较 `> >= < <= == !=`、括号、`and or not` 与显式 `p_...` 参数。窗口 2–120（lag 1–120），8 个参数，48 个语法节点，10 个深度层，最多 10 个指标，512 个 ASCII 字符。拒绝属性、索引、导入、任意函数、Python 代码、动态窗口以及未来数据。数值为有界整数或最多 8 位小数，内部 Decimal 计算。策略输出为不可变的规范参数绑定及表达式摘要。

```bash
python -m evoquant strategy-backtest --spec strategy.json --out runs/strategy.json
python -m evoquant verify-strategy runs/strategy.json
```

默认使用 240 条人工行情。可添加 `--csv market.csv` 使用经过用户授权的本地 CSV；已声明市场格式再提供对应 `--profile profile.json`，费用由市场规则声明，不能通过手工参数覆盖。输出路径必须新建。报告含原始配置、规范表达式 ID、预热与逐日目标状态、可核对指标数值（所有分支的指标均列出，未预热为空）、现有引擎完整订单/成交/曲线及现金、持有、趋势 20 对照。验证命令需使用相同输入，对整份报告重新计算和逐字段比较；篡改则拒绝。

## 参数网格与训练/样本外复验

```json
{
  "schema": "evoquant.expression-grid/1",
  "expression": "close > sma(p_period) and momentum(5) > 0",
  "parameters": {"p_period": [5, 10, 20, 40]}
}
```

```bash
python -m evoquant strategy-study --grid grid.json --out runs/grid.json --min-train 80 --test-size 60 --gap 1
python -m evoquant verify-strategy runs/grid.json
```

所有参数值提前固定，网格最多 16 个不同绑定策略。每折以历史前缀训练，至少留一个完整交易记录的隔离区；测试段互不重叠，每折重新从现金开始，指标独立预热。所有候选分别计算原成本与双倍成本，必须在训练两种成本情景中净收益非负、至少一笔模拟成交且未触发风控停止才可参与选择。按两种训练收益中的较差值排序，再以回撤与稳定身份打破平局。没有合格候选就保持现金；不能看到测试数据再选候选。

样本外固定候选，比较趋势 20、现金和持有，并重算双倍固定费/比例费/滑点成本。报告保留全部试验、折边界、每折输入摘要、候选身份和完整指标，并分别记录两种样本外成本情景的非零成交、回撤停机与非负收益验收信号；该信号不批准部署。2–8 折；训练及测试必须覆盖最长指标预热之后至少两条记录。算力预算按策略和指标窗口保守限制。测试折非统计独立样本；没有多重检验校正、统计显著性或自动部署结论。

## 图形化客户端

原生桌面「10 策略工坊」输入表达式及单次参数／候选网格 JSON。沿用行情页的本地输入、回测页的风控配置及样本外页的窗口。点击回测或参数研究将保存独立运行目录和原始规格；仅读取本地历史行情，不调用实时接口或真实交易。历史记录可重新打开并复验，发现原始配置或报告变化时拒绝通过。

现阶段指标只使用收盘，未处理复权、公司行为、实时事件、组合配置与未来标签；不得把人工夹具表现、候选筛选或统计描述当成投资建议。

## 参数平台稳健性（独立报告格式）

策略工坊新增「参数平台稳健性」；CLI 在研究命令末尾添加 `--robust`：

```bash
python -m evoquant strategy-study --grid examples/strategy-grid.json --out runs/plateau.json --robust
python -m evoquant verify-strategy runs/plateau.json
```

每个变化参数轴都必须有紧邻的较大、较小候选值；边界值不入选。中心和全部单轴紧邻候选都须通过训练阶段的成交、非负收益与双成本风控规则，且邻域最差情景收益的最大差距不超过 **5 个百分点**。选择邻域最差情景收益最高的平台中心，其次考虑离散程度、回撤和确定性身份。如果不存在完整合格平台，保持现金，不退回最高收益点。每个参数轴只有两个值时没有内部点；建议为需要研究的轴声明至少三个值。这是离散网格敏感性检查，不是连续参数空间保证。

测试数据不参与选参。对每折固定策略和趋势 20 对照按同一日期配对每日模拟净权益简单收益，现金和预热日也保留。基准与双倍成本分列，每折独立按 10 日不重叠区块描述，区块不会跨越折、隔离期或现金重置。至少 4 折及 12 个完整区块才展示区块均值、范围和正收益块数量；不足则明确标为证据不足。即使达标也不代表统计独立性、显著性、置信区间或多重比较控制，不批准真实交易。旧版普通研究报告不改变，新的稳健性报告同样整份复算。

## 多因子策略族与训练回执（v0.4.0）

桌面「10 策略工坊」的「多因子策略族」或命令行：

```bash
python -m evoquant strategy-family --catalog examples/factor-catalog.json --out runs/family.json
python -m evoquant verify-strategy runs/family.json
```

目录提前声明 2–4 个命名策略族、合计最多 16 个不同白名单绑定表达式；每个变化参数轴至少三个值。示例是趋势与动量确认、RSI 过滤、有限窗 EMA 与波动率过滤共三个族。各族只在本折训练区筛选收益离散不超过 5 个百分点且中心与紧邻策略都通过双成本、成交、风控条件的平台中心；全局仅使用训练平台最差收益、离散、回撤和确定身份挑选一个胜者，无合格才保持现金。只评估胜者/现金及固定对照的本折留出，不对各族逐个看留出再选。目录示例和结果不是投资建议。

可选 CGK（安装项目 `.[cgk]`）可从已完整复验的报告学习训练门禁回执：

```bash
python -m evoquant factor-learn runs/family.json --db runs/factor-training.sqlite --budget 3
python -m evoquant factor-learn runs/family.json --db runs/factor-training.sqlite --budget 32
python -m evoquant factor-learn runs/family.json --db runs/factor-training.sqlite --budget 0
```

训练身份单独绑定该折历史前缀、已声明市场限制、目录及配置，不包含当前留出数据摘要。宿主完整复验后，CGK 只接收训练身份、候选摘要和布尔训练门禁，不输入行情、当前留出盈亏、生成代码或订单；每次最多指定预算条新实验回执、跨进程续接、重复不计票、有冲突拒绝。扩展训练可包含更早已经结束的历史窗口，但不用于回头修改先前的选择。零预算审计现有账本不添加新实验。桌面可从已复验策略族报告显式点击「CGK 学习本次训练（可选）」，每次最多 32 条。此阶段是受控训练证据学习，不代表自主发现盈利策略；不改变选参或部署。

## 外部样本统计验证（v0.4.0）

需要预先固定候选表达式及独立样本目录，不能把滚动折、逐日收益或同一市场的相关数据当作独立试验。先用人工样本了解流程：

```bash
python -m evoquant external-demo --out runs/external-input
python -m evoquant external-validate --manifest runs/external-input/manifest.json --out runs/external-report.json
python -m evoquant verify-external runs/external-report.json --manifest runs/external-input/manifest.json
```

清单 `evoquant.external-validation-input/1` 包含全部模拟配置、声明训练截止日（所有样本需严格晚于该日）、1–8 个命名固定表达式、2–64 个有限本地 CSV 样本（附原始 SHA-256，声明市场需要另附 profile 文件与 SHA-256），及 `independence: {mode,basis}`。程序拒绝绝对路径、逃逸路径、符号链接、篡改文件、重复策略/样本和仅改日期的同一价格路径。每个样本独立现金起步、完整预热，分别对照趋势 20 和双倍成本；不进行选参或排除不利样本。桌面可选清单后冻结完整副本，历史记录可复验。

默认 `mode: descriptive` 仅描述。即使设定 `declared_independent`，不足12个样本、日期范围重叠、独立依据过短或某假设不足12个非平局单位时也不给该假设统计推断。双倍成本下每个外部样本的相对区间净收益正负构成一个配对符号，单侧精确二项尾概率；平局不计入有效单位，无成交和风控停止不能从评估样本剔除。对所有提前声明的假设执行 Holm 校正（无结果假设也占分母），固定 0.05 家族错误率条件阈值。分别保留无成交、风险停机与胜负，概率用精确分数表示。基准成本不作为额外显著性检验。算法依据：[NIST Sign Test](https://itl.nist.gov/div898/software/dataplot/refman1/auxillar/signtest.htm) 与 [Holm (1979)](https://doi.org/10.2307/4615733)。

**独立性及事前注册不是软件可认证的事实。** 非重叠日期和文件哈希只能提供部分隔离证据；条件 p 值必须依赖调用者确实具有外部独立抽样依据。人工夹具仅演示统计机制，不是金融收益或模型质量证据；没有充分独立样本就保持描述性结果，不批准部署。

## CGK 主动探索、冻结候选与独立复验

这一步与「多因子策略族」全量评估不同：CGK 1.2.0 的实际 `next_point` 利用已测训练门禁主动选择下一未测参数点（端点、边界或覆盖）。宿主预先声明目录，每族只允许一个变化的有序参数轴，合计至多16个不同候选；每次最多16次新探测，每次探测运行原成本和双倍成本两次确定性回测。示例目录三族15候选。目录内是白名单参数搜索，不生成或执行任意代码，也不宣称新理论或盈利策略发现。

```bash
python -m evoquant factor-explore --catalog examples/exploration-catalog.json --db runs/explore.sqlite --budget 4
python -m evoquant factor-explore --catalog examples/exploration-catalog.json --db runs/explore.sqlite --budget 4
python -m evoquant factor-explore --catalog examples/exploration-catalog.json --db runs/explore.sqlite --budget 0 --audit
python -m evoquant factor-explore --catalog examples/exploration-catalog.json --db runs/explore.sqlite --budget 0 --seal
```

传入的 CSV **全部是训练数据**；独立留出不能放进训练文件。SQLite 每个探测独立事务，记录 CGK 选择原因、实际候选、两种成本结果及顺序哈希回执。中断后按训练身份恢复，普通续跑不重算历史探测，显式审计或冻结时全量独立重算。只在已测中心和相邻两点通过训练门禁且收益差≤5个百分点时形成候选，未测邻点不能推断；部分搜索冻结不会伪装成完整搜索。没有合格平台则封存空候选。冻结后禁止追加试验；若需新训练任务，使用新目录/SQLite 并保持独立研究记录。

冻结结果含 `review_hypothesis`、训练截止日与回执摘要。使用完全相同的候选及截止日构成外部验证清单（风险配置保持一致；声明市场各自费用由规则提供）。独立复验使用不同的外部文件，各样本起始日严格晚于训练截止日；验证报告不会回写 CGK 或修改冻结选择。

```bash
python -m evoquant factor-review --catalog examples/exploration-catalog.json --db runs/explore.sqlite --manifest runs/external/manifest.json --out runs/frozen-review.json
python -m evoquant verify-factor-review --catalog examples/exploration-catalog.json --db runs/explore.sqlite --manifest runs/external/manifest.json --report runs/frozen-review.json
```

在 Win 桌面「10 策略工坊」使用当前行情和多因子目录：点「CGK 主动探索 4 次」续接，确认后点「复验并冻结训练候选」，生成 `sealed-hypothesis.json`；有候选时点「冻结候选外部复验」选择匹配清单。训练输入与外部验证输入分别冻结，历史目录可独立复验。CGK 只接触训练门禁，不看到外部收益，也不自动下单或部署。没有真实独立金融样本的情况下，统计结果保持描述性。

## 策略族学习前的日线检查

在 Studio 2 的「CGK 学习已复验策略族」选「原训练回执」，或执行 `factor-learn`。完整复验报告后，每折单独检查截至训练结束日的行情。下列情况会跳过该折，不开新实验、不消耗预算。所有折都被拦截时不创建新数据库。

- 已声明为加密现货的相邻日线间隔超过一天。无市场声明的 CSV 和股票不假设每天交易。
- 昨收与今开，或当日开盘与收盘，较高价格达到较低价格的两倍。
- 连续五个可交易日的开盘、收盘和成交量三者均完全相同。
- 训练期内没有可交易日。

这些阈值用于人工复核。真实跳价、拆股和低流动性也可能触发。系统不会填充缺失价格或修改来源文件。检查异常时请先核实原始数据，再重新生成报告。历史回执不删除，跳过的窗口不会核对其旧回执。返回的 `quality_blocked_folds` 是被拦截的折数，`complete` 为 false 时先检查此字段再决定是否增加预算。

正常窗口的 `training_failures` 按风险停机、无成交、基础成本亏损、双倍成本亏损的顺序为每个未通过门槛的候选归入一个主因。统计覆盖该折所有训练候选，与本次新增回执数分开显示。诊断保留在宿主结果中，CGK 仍只接收原有训练证据。
