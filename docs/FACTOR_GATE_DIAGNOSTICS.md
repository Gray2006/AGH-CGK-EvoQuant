# CGK 可选训练门限组件诊断（人工样本）

现有 `factor-learn` 与 `evoquant.factor-learning/1`、其 SQLite 日志原样保留。它记录训练候选总体是否通过，未通过只给 experiment_failure。本模式是独立的、有界训练原因记录，不将总体失败直接猜成具体金融原因，不改变策略筛选，也不自动应用训练结果。

## 人工样例运行

安装项目可选依赖（项目当前固定 CGK 1.2.0 的具体源码提交），然后用仓库内的人工行情生成完整因子家族报告：

```bash
python -m evoquant strategy-family --catalog examples/factor-catalog.json --out runs/artificial-family.json
python -m evoquant.factor_gate_diagnostics --report runs/artificial-family.json --db runs/gate-diagnostics.sqlite --budget 3
python -m evoquant.factor_gate_diagnostics --report runs/artificial-family.json --db runs/gate-diagnostics.sqlite --budget 128
python -m evoquant.factor_gate_diagnostics --report runs/artificial-family.json --db runs/gate-diagnostics.sqlite --budget 0 --out runs/gate-receipt.json
```

本模式的输入报告必须明示 `source=synthetic`，并且快照与仓库内固定人工生成样本的完整数据、原始字节及摘要完全一致。不接受真实、用户私有、市场 profile 或伪装成相同字节的改写行情。

API：`diagnose_family_training(snapshot, report, db_path, *, budget=32, market=None)`。报告采用 `evoquant.factor-gate-diagnostics/1`，独立数据库必须使用新文件或同类既有日志；旧 CGK / factor-learn 日志不被打开写入。预算每次 0–128；同一 scope 最多 16 候选 × 2 成本情景 × 3 组件，日志最多 64 个 scope。

## 从真实门限分量取证

宿主首先完整重新计算因子家族报告，并与原报告规范化字节精确比较；包括训练/留出部分，防止篡改任何字段而借用报告。**此步骤是宿主报告复验，不是 CGK 学习输入。** 进入诊断和日志的内容仅来自已冻结训练 trials 的三个现有门限：

| 分量 | 通过条件 | 未通过的固定类别 |
|---|---|---|
| nonzero_fills | fills > 0 | no_fills |
| not_risk_stopped | not risk_stopped | risk_stopped |
| nonnegative_net_return | net_return >= 0 | negative_net_return |

分别对每个训练 scope、每个候选、基础成本/双倍成本分别生成三条布尔观察。可同时出现多项失败，并非互斥。所有分量的联合布尔值必须与原训练候选的总体 eligible 一致。此处只诊断原 gate 的真实三个分量，**没有推测未入选的其他原因**（例如局部 plateau、排序或家族竞争），没有认定止损触发根本经济原因，更没有验证新策略泛化。

每条 sample ID 是固定 schema + scope 摘要 + candidate 摘要 + scenario + component 的规范化 SHA-256。成功分量用实际 CGK 1.2.0 `TaskLedger.record(Task(...), strategy, passed=True)`，失败分量使用 `passed=False` 及相应固定 problem；每个训练 scope 的 `Fact` 绑定经过复验的训练 evidence 摘要。CGK 不接收价格、收益数字、成交数数值、具体订单、策略表达式、自由文本输入、真实/私有数据或留出摘要。只保存规范化标识、布尔值、预定义标签和摘要，不调用模型、不消耗模型 Token。

## 预算、恢复与审计

- 独立 SQLite 文件识别标记防止意外混入旧日志；宿主 scope 元数据、预留 receipt 及 CGK 实际记录彼此校验。
- 每次预算限制新增 CGK 分量记录数，不包括对已经存在且完全匹配的预留标记的修复。重复运行同一已完成 scope 不新增记录；0 预算为只读审计，必须提供已有日志，不写 fact、不新增 attempt、不完成待定标记。
- 初次写入先保留固定 scope/样本预留，调用 CGK API，在记录一致后才标记就绪/完成。若进程中断在 CGK 写入前，待定样本仍可继续；若中断在 CGK 写入后，续跑检查准确匹配后完成宿主标记，不重复 CGK attempt。SQLite 主键及精确核验拒绝并发冲突。
- 报告或日志篡改、固定结果冲突、已完成 attempt/fact 丢失、无保留标记的 CGK attempt、混入其他 CGK 功能/项目皆拒绝。不是外部签名或恶意整库替换的认证；本地证据及预算服务必须由用户控制。新文件初始化中断且尚未形成识别标记时不要误当已有日志，可选择新日志重新初始化（当时无训练 attempt）。
- 新报告按 scope 输出训练摘要、预期/已录/提交/待定数量、每条稳定样本的布尔分量与固定失败类别，以及总体已知和已录失败计数。complete 只说明冻结训练分量的 receipt 覆盖，不意味着策略全部通过、成功学习、未见样本泛化、市场盈利或可部署。

所有测试均使用仓库固定人工样本；没有外部账户、行情下载、实际交易、策略部署或费用支出。本模式是可复验的观察与记录机制，不是自由自主学习或金融决策代理。
