# 多资产组合配置与组合级风控（下一版开发候选）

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
