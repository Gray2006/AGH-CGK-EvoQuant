# 挖掘策略自动接入组合：冻结计划与首次结果（v0.5.0）

先使用本地、同币种的每个资产独立训练行情和因子语法，通过 `factor-mine` 生成完整训练回执。组合计划提前指定 2–8 项资产、资产预算、最多 1–4 个策略袖套、权重方式、成本、风险和外部样本文件摘要。系统重新计算每个训练挖掘报告，按已验证训练排名、不同原子集合选取前 K 个合格策略，均分袖套权重（六位小数、最后一项补齐）；无合格策略则该资产保留现金。这不是预测、真实市场投资组合推荐或已证实的策略分散化。

## 完整流程

```bash
python -m evoquant portfolio-compose-demo --out runs/compose-input
python -m evoquant portfolio-compose --plan runs/compose-input/compose-plan.json --out runs/committed-portfolio
python -m evoquant portfolio-compose-status --bundle runs/committed-portfolio
python -m evoquant portfolio-compose-run --bundle runs/committed-portfolio --commitment <输出的承诺摘要>
python -m evoquant verify-composed-portfolio --bundle runs/committed-portfolio --commitment <同一摘要>
```

示例为三个不同人工资产、120 个较早训练记录与随后 120 个同步外部记录。不是实际证券数据。计划格式 `evoquant.portfolio-compose-input/1` 参见示例文件，资产包括训练 CSV、其 SHA-256、完整挖掘报告及其 SHA-256、外部 CSV 及其 SHA-256。费用/风控须与训练完全一致；外部资产起始日必须严格晚于**全部**训练截止日，且外部日期严格对齐。同币种通用整数股即时结算，不适用于未经验证的 A 股/跨币种执行规则。

`portfolio-compose` 只复验训练、生成袖套、读取验证输入的文件/日期/价格格式和摘要；不计算外部收益。将选出的表达式、证据身份、完整规则及外部数据摘要冻结到 SQLite 和 `commitment.json`。只有独立的 `portfolio-compose-run` 才计算固定组合、原双成本及相应基准并事务写入唯一首次结果。重复运行只能返回相同回执（丢失结果文件可从数据库恢复）；不同承诺、修改冻结文件或冲突的结果一律拒绝，复核模式重新计算。重新创建另一个工作区不能冒称原始一次性评估。

桌面「11 组合研究」的「挖掘→组合计划」留空即人工示例；点击「冻结组合」会显示每资产的自动选择、截止日和承诺摘要而不显示外部收益，再点击「首次结果 / 复验」展示固定结果，历史记录可重新打开。已冻结后不使用当前编辑的权重设置替代承诺。此功能是**本地防意外重复窥探机制**；没有外部独立数据保管方的时间记录，软件不能认证真正的事前登记、抽样独立性、现实市场盈利或可部署性。全部运行仅为模拟。
