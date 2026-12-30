# 多资产组合配置与组合级风控（v0.5.0）

EvoQuant 将同币种的 2–8 个**日期严格对齐**的本地日线资产放到同一个确定性模拟账本；不把独立单资产收益曲线直接加权冒充共享资金执行。每个资产可声明最多四个策略袖套及合计为 1 的袖套权重；上一完成收盘的多策略投票决定下一开盘可用目标，未就绪保持现金。不允许外汇折算、借钱、做空、跨币种净额或接入真实账户。当前是通用整数股、精确分币、即时结算模拟；不是 A 股 T+1、真实市场手续费或成交能力的认证。

## 快速开始

```bash
python -m evoquant portfolio-demo --out runs/portfolio-input
python -m evoquant portfolio-run --manifest runs/portfolio-input/manifest.json --out runs/portfolio.json
python -m evoquant verify-portfolio --manifest runs/portfolio-input/manifest.json --report runs/portfolio.json
python -m evoquant portfolio-study --manifest runs/portfolio-input/manifest.json --out runs/portfolio-study.json
python -m evoquant verify-portfolio-study --manifest runs/portfolio-input/manifest.json --report runs/portfolio-study.json
```

演示生成三个不同人工资产、每个两种策略，共 240 个同步记录；不是真实证券或收益证据。读取所选目录内 `manifest.json` 可修改资产相对 CSV 路径和原始 SHA-256、固定资产权重、各袖套的安全表达式及权重、初始金额、成本、总仓位和单资产权重上限、风险阈值及再平衡间隔。原始数据 SHA-256 和全部配置绑定，每次输出独立新文件，不能覆盖。在桌面「11 组合研究」可直接运行人工演示、导入组合清单并选择权重规则、间隔和单资产上限，查看共享净值与多成本，对照、训练优化及历史复验。

## 配置与风险规则

- `fixed`：声明资产配置权重 × 各激活策略袖套权重之和；不把闲置袖套强行分配到其他资产。
- `equal_active`：按各资产激活袖套权重（所有权重相同才为等权）比例分配；受单资产上限约束。
- `inverse_volatility`：根据此前完整收盘的滚动简单收益波动率及活跃票数分配。
- `greedy_min_variance`：使用同一历史窗口的配对收益协方差，非对角项缩减 20%、方差设下限，按 1 个百分点以内步进选择边际方差较低的资产。是有界确定性启发式，不宣称全局最优。

后两种完整风险预热之前留在现金。所有权重向下舍入，目标组合总仓位与单资产上限逐项检查。下一开盘先卖后买，按上日成交量模拟成交量上限和停牌、滑点、手续费；同成本净权益和共享现金由实际 PaperLedger、独立现金与持仓计算逐日核对。盘前/收盘组合回撤达到停止阈值后永久禁止新买入，逐会话尝试退出；停牌、周转限制或费用过高时记录无法退出/残留仓位。价格变化及交易成本可能造成实际标记权重超过上限，报告超限会话而不假装能强制成交。提供原成本与双倍成本、等权持有及其双倍成本、现金对照、净权益每日波动、252 日年化假设、集中度 HHI、实际仓位和费用。统一币种仅由调用者声明，不验证真实 FX。

## 训练区配置优化

默认提前声明四种权重规则及 5 日间隔；也可用 `--study study.json` 传入 `evoquant.portfolio-study-input/1` 格式（`modes`、`rebalance_intervals`、`min_train`、`test_size`、`gap`）。2–8 个配置。训练前缀内比较原与双倍成本、非负、非零成交、未停止条件，排名取较差训练收益，次序看超限次数和回撤；每折只向当期隔离留出评估单一候选或现金。每折独立现金和预热。所有结果完整复算；没有统计独立性、自动部署或实盘收益保证。真实金融样本需先固定独立留出清单与验证协议。

另见 [自动策略结构挖掘](FACTOR_MINING.md)：自动生成安全多因子表达式，所有传入行情均用于训练，不能将训练排名冒充留出证据。

## 多因子轮动与同期对照

在 Studio 2 的「策略实验室 → 组合与合约 → 组合训练优化与样本外」选择权重模式 `multifactor_rotation`。不提供研究 JSON 时，桌面端将轮动加入原四种配置，按组合清单的调仓间隔进行五组训练。提供研究 JSON 时只采用其中的模式与间隔。命令行可对上方人工组合运行以下预设。

```bash
python -m evoquant portfolio-study --manifest runs/portfolio-input/manifest.json --study examples/rotation-study.json --out runs/rotation.json
python -m evoquant verify-portfolio-study --manifest runs/portfolio-input/manifest.json --study examples/rotation-study.json --report runs/rotation.json
```

每个调仓日只使用此前已完成的收盘价。以 `risk_lookback` 个收益期为窗口，策略投票为正且累计收益为正的资产参加横截面排序。三项等权指标分别为累计收益、末价相对窗口峰值的比率、负日收益平方和的相反数。数值越高越好，同值取平均名次。名次和乘以两倍投票权重得到 `rotation_scores`。按分数比例分配并执行原有仓位限制，未预热或无人入选时目标为空仓。实际成交受停牌、流动性及风控约束。

包含轮动的研究要求所有候选在训练期两档成本下均有成交、净收益严格为正且未触发停机。每个留出窗另行记录固定轮动与相同预热、间隔、原始策略投票的 `equal_active` 对照。对照按投票分配，只有票数相同时才等权。差值包含正动量筛选和排序配权两者的影响。同期对照独立于入选结果，即使退回现金也保留。反复依据留出表现调参会污染留出集，正式评估需另行冻结未使用的真实样本。

[美股真实日线验证与因子筛选记录](research/us-rotation-2015-17/README.md)
