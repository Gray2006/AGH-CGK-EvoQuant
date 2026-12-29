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
