# 本地历史行情批量归档

桌面“数据”栏支持“历史行情批量导入前审计”和“批量导入历史行情归档”。适用于自己已获准使用的券商、交易所或公开研究行情导出，无需账户、密码或额外服务。公开可下载不代表无限制转载；仅本地研究和自行声明的来源，软件不能认证完整上游权利。

清单 `schema=evoquant.market-batch-input/1`，字段：
- `dataset_kind`（synthetic、sample 或 declared_full），`scope`（mainboard 或 all），`source`、`roster_source`、`calendar_source`（真实出处说明）。
- `authorization`：实际拥有本地研究权限时填 `owner_declared_local_research_authorized`，人工数据填 `synthetic_fixture`。此声明不是软件独立授权证明。
- `as_of`：实际报告截点 UTC；`calendar`：单独声明的 11–366 个递增交易日，不能从现有行情反推其交易日历并掩盖缺日。
- `captures`：每个对象含 `session`、`captured_at`（实际证据捕获 UTC）、`roster_file`、`roster_sha256`、`bars_file`、`bars_sha256`。文件与清单同目录、普通 CSV，不能越目录或软链接。每日证券及行情表头沿用 market-scan 的规范（历史当时已知的板块、状态和价格到达时点；不能伪造）。

```bash
python -m evoquant market-batch-import --manifest bundle.json --out audit.json
python -m evoquant market-batch-import --manifest bundle.json --archive new-history.sqlite3 --out receipt.json
```

审计显示缺失/迟到、实际覆盖、固定不重叠最多120日模型窗口及末端不可用短窗口。缺整个交易日则拒绝归档，不补行情；部分证券缺失可保留原始归档且明确覆盖不合格，不能自动训练或晋级。全市场阈值仅声明范围/本地记录核对，非真实全市场来源认证。

归档使用一个 SQLite 事务，校验整条哈希链后独占发布新文件（同文件系统需支持硬链接；不支持即拒绝，绝不覆盖）。已有归档保持不变；底层批量追加遇冲突整批回滚，完全相同捕获重试保持同一链头。已归档可用原 `market-archive export` 按审核计划分段导出，或原扫描入口处理；报告只提供窗口计划，不自动在多个重叠窗口拟合/挑选结果。跨窗也不等于独立市场统计证明。
