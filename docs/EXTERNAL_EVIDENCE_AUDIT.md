# 外部策略验收：重复经济路径审计（新契约）

此功能只用于本地离线研究。它不是策略推荐、收益证明、资金管理或真实订单系统。

## 为什么需要新的审计

原 `external-validate` 使用明确声明的独立性、日期范围和输入文件/价格量指纹来决定是否提供条件符号检验。然而，单一报价轨迹如果整体乘以不同正整数、改日期和成交量，旧指纹会变化。它们不应被当作多条独立外部证据。即使各段日期不重叠，研究人员仍需核查样本来源、数据修订、采样方案及潜在相关性。

新增契约固定检验任意两个 episode 间连续 **22 条观测** 的开盘/收盘价格形状。22 条对应固定比较策略 20 条收盘预热加两条观测。这是预设保守数据检查阈值，不是统计显著性阈值。使用精确有理数比较每个收盘与当前开盘、下一开盘与当前开盘的比值；任一整段共同价格倍乘、日期或量的修改不能改变窗口形状。也检查部分重复片段，不要求两段长度相同。对于每对 episode 仅报告一个可复算窗口见证，连同位置、日期、哈希和整段比例路径是否一致。

检测到重复窗口时：保留全部 episode 和原有候选，不删坏样本、不重新选择策略；本次审计结果只允许描述性统计，在新验收报告中所有条件符号检验、Holm 调整 p 值及条件拒绝判定均为 `null`。合成回归例中，12 个统一比例副本旧报告出现 12 次胜出、条件 Holm p=1/2048；新契约识别 66 对重复并阻止条件推断，仍保留全部 12 场模拟结果。此例是确定性机制复现，不是市场收益或概率。若没有匹配窗口，也**不能**证明数据独立；原外部独立性声明和非重叠、数量等门槛仍须满足，原条件符号检验假设不变。

## 使用方式

输入仍然采用项目现有 `evoquant.external-validation-input/1` 的固定清单（可使用 `evoquant external-demo` 生成明确人工样例）。在访问结果前冻结清单及数据，不应反复使用测试结果改候选或筛选 episode。

```bash
# 仅输入审计，不运行策略，不产生收益、p 值、模型调用。
python -m evoquant.external_evidence_audit preflight --manifest ./panel/manifest.json --out ./panel-audit.json
python -m evoquant.external_evidence_audit verify ./panel-audit.json --manifest ./panel/manifest.json

# 带严格输入检查的完整离线验收；输入重用时只提供描述性结果。
python -m evoquant.external_evidence_audit validate --manifest ./panel/manifest.json --out ./panel-validation.json
python -m evoquant.external_evidence_audit verify ./panel-validation.json --manifest ./panel/manifest.json
```

输出路径必须全新，不覆盖原文件。审计完整绑定输入清单与已验证的行情；新完整报告的审计和收益计算使用同一批已解析的只读对象。复算验证整个报告，不依赖报告中的自报结果。Python API 为 `audit_report(manifest: Path)`、`audited_validation_report(manifest: Path)` 和 `verify(manifest: Path, report: dict)`。

仅新命令产生 `evoquant.external-evidence-audit/1` 与 `evoquant.external-evidence-validation/1`；后者 `constrained_result` 是新约束下的描述性或条件结果，并非旧 `external-validation/1` 文件。旧命令、旧承诺和报告复算不改变历史行为，旧版前端未接入此附加审计。优先使用新命令检查新证据；旧报表可重算不代表满足新证据门槛。

范围：检测精确连续比例路径，不保证发现近似、错序、较短片段或经济相关性；平价/周期重复即使偶然也保守禁止条件推断。哈希只是可复算的内容绑定，不是签名或真实性证明。外部数据、规则、市场交易日和假设仍需独立核实；没有 API、账户、模型、自主策略晋升或自动部署。

### Studio 2 desktop

In the existing strategy workspace, the advanced **独立外部证据审计** action uses the native manifest picker, creates a new run with frozen copies, and supports “仅检查” (default, no outcomes) or “验证并复算”. The verified history can be replayed under the new `external-audit-` run type. The original external validation/commitment actions and their old report contracts are unchanged. This action is desktop-local for now: arbitrary external episode manifest paths are not exposed through the private online gateway.
