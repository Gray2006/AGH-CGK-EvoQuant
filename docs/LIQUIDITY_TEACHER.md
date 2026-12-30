# 真实历史量价、方向与五日经济目标

[固定研究协议](LIQUIDITY_TEACHER_PROTOCOL.md)定义新的 2026 独立期；不把已测试的2024/25当盲测。
借鉴公开量化研究的多源信号与经济收益目标，五个实际回归教师（Ridge、Huber、HGB、随机森林、梯度提升）
训练轻量学生；13收盘特征与25量价/方向特征独立对照，等权与自适应同时报告。
**成交量与买卖方向不是账簿深度**：流向只表示该池真实 swap 的交易者侧。
所有用户数据须有合法许可与可追溯冻结来源。

## 本地输入及执行

固定来源 [Open Prices Zenodo](https://doi.org/10.5281/zenodo.24342126) CC BY 4.0 单池 UNI/USDC；
分别准备2024、2025、2026固定区间的方向OHLC CSV、EVO generic CSV 和各文件 SHA256，清单
`evoquant.liquidity-flow-input/1`（字段请见 `load_manifest`）。清单引用同目录 basename，
禁止越出目录、符号链接、未声明文件及输入哈希变化。精确核对每天双向成交笔数、UNI和USDC成交量之和、
原高低开收关系、首末记录时间、价格8位半偶舍入和整UNI成交量向下取整；没有补日。
数据仍是有真实来源的回顾性输入，不是独立来源认证或实时到达证明。

```sh
evoquant liquidity-flow-audit --manifest flow-manifest.json --out audit.json
evoquant liquidity-flow-audit --manifest flow-manifest.json --verify audit.json
# 独立研究环境需要可选 sklearn，不加入默认核心依赖
python examples/liquidity_teacher_study.py --manifest flow-manifest.json --out study.json
evoquant liquidity-teacher-replay --manifest flow-manifest.json --report study.json --out replay.json
```

Studio 2 数据高级「真实历史量价与流向质量审计」显示各期对账及方向数量；
策略高级「量价流向模型执行复验」重新计算冻结系数、同阈值、五日目标决策的实际引擎输出，
表格显示净收益、回撤、完整平仓周期及胜率。复验明确不重新训练或选择阈值，结果不是实时成交。
训练脚本及模型示例不增加桌面依赖。

## 实际固定期结果

2024-2026 10月31日共1,035个UTC连续日、119,966笔有效链上成交，方向汇总与原行情全部对账通过。
2024训练339日记录（五日双成本目标）及170前向软标签；2025同条件五阈值比较。
四模型均未达到2025预定的正收益、两成本各至少3完整平仓周期且胜率至少50%、最大回撤20%门槛；
价格直训阈值1%虽双成本净收益+6.9393%，但仅9个完整周期、3盈利（33.33%），正确拒绝。
2026独立304日冻结测试，所有研究模型保持现金、零交易，无法估计胜率，**不证明蒸馏有效**。
单一池持有参考净收益原/双成本约−31.94%/−34.10%，20日趋势约−15.15%/−16.03%；这不是实际交易或A股效果。
不能因本次避免了亏损而将空仓认作高胜率。授权完整真实数据、来源及模型回执私下保存，不将原始行情推入公开库。
未来改进优先多个独立资产及不同预登记验证时段；收益目标须与胜率、盈亏比和最大回撤分别报告。
