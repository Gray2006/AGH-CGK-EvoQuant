# VPS 现货参考研究与本地成交归因

EvoQuant 集成 [Gray2006/VPS](https://github.com/Gray2006/VPS) 的离线参考因子、因果回放、冻结多时段留出与成交归因。代码子集保留 MIT 许可（`src/evoquant/vps_reference/LICENSE.txt`），不依赖 VPS 安装包，也不引入其交易网关、账户、模型包/反馈、自更新服务或密钥。EVO 自有 Decimal 合约/市场/组合引擎保持独立；VPS 参考使用原始浮点及单位名义金额口径，便于对照，不声称具有交易所级成交精度。

## 快速开始：全部人工数据

```bash
python -m evoquant vps-reference-demo --out runs/vps-fixture
python -m evoquant vps-spot-study --history runs/vps-fixture/history.json --plan runs/vps-fixture/plan.json --out runs/vps-fixture/spot.json
python -m evoquant verify-vps-spot --history runs/vps-fixture/history.json --plan runs/vps-fixture/plan.json --report runs/vps-fixture/spot.json
python -m evoquant vps-fill-audit --fills runs/vps-fixture/fills.json --contracts runs/vps-fixture/contracts.json --provenance runs/vps-fixture/provenance.json --initial-equity 100 --out runs/vps-fixture/audit.json
python -m evoquant verify-vps-audit --fills runs/vps-fixture/fills.json --contracts runs/vps-fixture/contracts.json --provenance runs/vps-fixture/provenance.json --initial-equity 100 --report runs/vps-fixture/audit.json
```

原生桌面「13 VPS 复盘」可留空运行两类人工演示，或指定相应的本地输入。工作目录储存本地冻结输入、结果，历史记录能完整复验；不联网，不上传任何文件。用户对本地工作目录权限和数据许可负责。

## 固定多时段现货验证

计划格式 `vps.spot-research-pilot/1`。先固定 UTC 日线范围、品种、唯一训练截止点、2–8 个连续互不重叠留出区间、原/双倍成本与有限训练参数网格。示例用 3 条 160 日人工历史的前 100 日训练，两段各 30 日留出。至少两标的，明确现货 `SPOT`，仅一级单位名义金额、只做多，不借款/做空/资金费。每根数据必须闭合，`t` 为 UTC 开盘毫秒，`o,h,l,c,v`，不得静默补缺失日期。

- 实际复用 VPS 纯因子：20/60 期动量、5 期反转、低波动、EMA、量能；相对排名，BTC 市场状态过滤。固定默认因子权重，上一完整日信号，下一开盘成交，既有参考规则限制预算；非真实撮合、非自动策略推荐。
- 训练两种成本均非负且有成交才具备资格；以较差收益和回撤排序，无合格候选不强选。
- 每段留出独立现金起步，前 61 根此前历史只用于预热，参数保持前面已固定的唯一胜者；与现金（0）及同成本等权首开盘买入末收盘估值对照。列出每段净收益、回撤、成交、费用、换手和集中度；两段压力均为正只是本地试验门槛，不保证真实收益。
- 原始报告身份、输入文件摘要与源回执一并绑定。重放完整重新计算，不覆盖原文件。不是外部预登记或独立抽样证明；不能看完再改计划并宣称是同一实验。

### 验证本地原始历史页面（可选）

只使用自己有权使用的本地数据。对于合法自行留存的 [OKX 历史数据](https://www.okx.com/docs-v5/en/)，可提供 `--receipt retrieval.json --capture-dir raw-directory`。明示官方历史蜡烛图 URL 与 SPOT `1Dutc`，逐页验证请求参数、分页、返回代码、长度、数据摘要、取数时间、已闭合标志和完整日期；重新构造归一化行情并与用户输入比较。该证明验证本地一致性，不是交易所签名认证或历史实际可用时间认证；不联网补数据，不声称当前产品规格适用于任一历史时期。

回执是 `{"pages":[...],"history_file_sha256":"..."}`；每页包含 symbol、instrument、url、retrieved_at_utc、filename、raw_sha256、bytes、rows。文件名必须是本地普通文件，URL 固定为 `https://www.okx.com/api/v5/market/history-candles`，参数 `instId,bar=1Dutc,limit=100,after`。取数计划/原始响应及报告保留私有。请核实适用的[历史数据许可](https://www.okx.com/help/historicaldata-terms-and-conditions)和[API 条款](https://www.okx.com/en-gb/help/okx-api-agreement)；不再分发受限数据，不用此路径训练或评价 AI，代码不自动抓取价格。仓库及发行资产没有实际市场数据或用户结果。

## 本地成交归因

`fills.json` 是成交数组，要求 instId、tradeId、ts、fillPx、fillSz、fillPnl、fee、feeCcy、pnlCcy；ordId 可用于完整订单来源映射。必须显式线性 USDT 结算、基本单位合约面值（contract value），例如人工 `{"A-USDT-SWAP":{"type":"linear","settle_ccy":"USDT","ctval_unit":"base","ctVal":0.1}}`。费用采用交易所签名（负数消耗、正数返佣），金额单位不明直接拒绝。未知来源保留 unknown，不根据编号前缀、品种或大额成交推定人为指令。可提供 `{"123":{"module":"trend","source":"local-decision-export"}}`，这是调用者声明而非认证。

报告分标的、模块和 UTC 周给出处于相同分母的毛利、费用与净额，以及未知来源比率、逐笔名义金额换手、最大正贡献、去除单标的账面净额、费用翻倍压力和净额对账误差。名义金额已含买卖两侧成交，不能再使用双边往返费率作为同一分母。初始权益（可选）必须是真实研究起始值而非当前余额。仅成交级已实现报告，不含资金费、未实现盈亏、转入转出等账户流水；不能据此宣布总体账户收益。完整报告可能含本地订单 ID/金额，保持私有。

VPS 参考及合约窗口研究都不部署策略或发订单，禁止将不同费用口径、未验证数据或不足样本包装为实际盈利。

## 新版可靠性报告与兼容复验

新建现货报告采用 `evoquant.vps-spot-reference/3`（内层 `vps.spot-window-report/3`）。输入需全区间每个品种的每根成交量严格为正；若有零成交量，研究拒绝整个快照，而不是在下根开盘时用尚未发生的当日全天量决定成交。该检查是保守输入门槛，不代表实际开盘一定有流动性，不能用于真实交易判断。

新建 /3 现货研究对同一标的同一开盘的策略成交数量累计设限，默认上限为上一根已收盘 K 线基础资产成交量的 1%。超限整单拒绝，不排队、不部分成交，平仓受阻时继续持仓。训练中任一成本情景受阻的参数组不能入选。留出段受阻则该段 within_liquidity 不通过。现金及理论等权对照不受限。该阈值用于压力筛查，无法推断真实盘口深度。
`reference.assessment` 将原来的压力正收益指示字段拆为独立条件：

- 每段基础净收益为正、双倍成本净收益为正；
- 每段分别超过与自身成本匹配的等权持有基准，不能仅因为赚钱就说策略优于基准；
- 基础及压力的收盘最大回撤不超过 10%（固定本地审查阈值），且每段各成本情境至少有 2 笔模拟成交；
- 只有每个留出段各个条件全部通过，才标明本地所有条件通过；输出每段差额、条件状态、通过段数及稳定性。无训练胜者时为弃权，未计算的轴为 null，而非伪造失败收益。

该阈值不证明真实风险承受能力。训练仍只按原训练评分规则选择一个冻结参数，不根据留出结果重新选择；条件通过也不等同于学习成功、独立样本验证或可自动部署。旧 `positive_all_stress_windows` 仅保留为兼容字段。任何输入/报告都不会自动应用到真实交易或模型。

已有 /1、/2 报告可原样使用原 `verify-vps-spot` 和桌面历史复验入口（按存量报告 schema 选择历史精确回放逻辑）；报告及输入摘要不会发生改写。旧格式通过复验仅确认历史输出一致，不代表通过 /3 的新输入、基准或风险判断。新建报告始终使用 /3。

## 有限本地任务批处理

同一个本地批次可以包含 1–16 个现货研究和成交审计任务。示例用上文生成的人工数据，在对应人工目录保存下列 manifest；输入使用相对于清单目录的 POSIX 路径（拒绝路径越界、符号链接及重复内容/配置）。

```json
{
  "schema": "evoquant.vps-batch/1",
  "tasks": [
    {"id": "window-study", "kind": "spot", "history": "history.json", "plan": "plan.json"},
    {"id": "fill-audit", "kind": "audit", "fills": "fills.json", "contracts": "contracts.json",
     "provenance": "provenance.json", "initial_equity": 100}
  ]
}
```

现货任务如需本地原始页面验证，可同时提供 `receipt` 与 `capture_dir`（缺一拒绝）；归因的 `provenance` 与 `initial_equity` 可省略。没有其他任务种类、网络接入、账户、模型调用、实盘或自动采纳能力。

```bash
python -m evoquant vps-batch-create --manifest runs/vps-fixture/batch.json --db runs/vps-fixture/batch.sqlite
python -m evoquant vps-batch-run --db runs/vps-fixture/batch.sqlite --max-tasks 1
python -m evoquant vps-batch-status --db runs/vps-fixture/batch.sqlite
# 在中断之后，继续同一个 DB；最多处理指定数量的待执行任务。
python -m evoquant vps-batch-run --db runs/vps-fixture/batch.sqlite --max-tasks 16
python -m evoquant vps-batch-export --db runs/vps-fixture/batch.sqlite --task window-study --out runs/vps-fixture/window-study.json
```

创建阶段固定清单摘要、任务顺序、每个输入的摘要及实际字节（总输入上限 64 MiB）。SQLite 任务执行与单条输出/错误记录在一个事务内提交；中断未提交的任务保持待执行状态、已提交任务不会重复计算。每轮最多执行 1–16 条，默认 1；失败的确定性输入/执行错误被记录为终止失败，不自动重跑；如修改输入须另建批次。已完成结果可导出原字节（单任务上限 8 MiB），既不重新计算，也不覆盖已存在文件。并行本地工作进程排队持有写事务，避免重复执行已提交任务；该机制不是分布式作业服务。

状态与导出校验本地清单、输入、结果和失败记录的摘要；不证明 SQLite 日志未被完全重写，也不保证断电、网络文件系统或磁盘故障下的可用性。请保持在本地磁盘，创建必须完成才能开始运行；若创建未完成则不要把不完整数据库当作研究结果。不要将批次 DB 用作公开资产，它含冻结输入字节、验收结果及错误信息，可能包含用户交易细节或受许可约束的行情数据。原始行情及报告应保留在用户私有环境，不上传、不用于 AI 模型训练/评价。可恢复批处理仅协调有限的确定性本地计算，不把已消费历史变成独立外部证明。
