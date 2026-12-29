# 多资产历史来源与数据质量审计

本地数据审计独立于策略研究，只读取调用方明确声明的已有历史缓存及日历。不开启行情下载、账户、交易、模型或回测，不输出收益或自动推荐。审计通过不等于交易所可执行、独立数据认证或适合投资。

## 输入

首先按已有 `history-import` 机制制作内容寻址缓存（原始历史、市场投影、规则 profile、历史 manifest）；每个标的准备范围完整的本地独立日历文件。日历格式与 `verify_calendar` 一致：

```csv
market,instrument,currency,date,open_at,close_at
US_EQUITY,ART-0,USD,2024-01-02,2024-01-02T14:00:00Z,2024-01-02T21:00:00Z
```

在这些文件的共同根目录准备 `audit-input.json`。字段如下；摘要替换为实际本地文件 SHA-256（下面的值仅表示格式，不是实际数据摘要），所有日期和数值为人工示意。

```json
{
  "schema": "evoquant.multiasset-data-audit-input/1",
  "currency": "USD",
  "first_session": "2024-01-02",
  "last_session": "2024-01-07",
  "as_of": "2024-01-09T23:00:00Z",
  "config": {
    "initial_cash": "10000", "fee_fixed": "1", "fee_bps": "5",
    "slippage_bps": "10", "max_allocation": "0.90",
    "max_drawdown": "0.20", "max_volume_fraction": "0.01"
  },
  "assets": [
    {
      "symbol": "X0", "folder": "cache/<实际内容寻址目录>",
      "history_manifest_sha256": "<manifest.json原始字节SHA-256>",
      "profile_file_sha256": "<profile.json原始字节SHA-256>",
      "calendar": "calendar-0.csv", "calendar_sha256": "<日历原始字节SHA-256>"
    },
    {
      "symbol": "X1", "folder": "cache/<另一内容寻址目录>",
      "history_manifest_sha256": "<manifest.json原始字节SHA-256>",
      "profile_file_sha256": "<profile.json原始字节SHA-256>",
      "calendar": "calendar-1.csv", "calendar_sha256": "<日历原始字节SHA-256>"
    }
  ]
}
```

所有资产必须声明同一范围的实际首/末会话（不是假定连续自然日）和共同研究截止时刻。“历史 manifest”绑定原始历史、投影以及规范化 profile 摘要；另行声明 manifest、profile 原始字节和日历摘要，防止仅使用格式化或重新解释后的文件。缓存目录名称必须是已有内容寻址规则生成的摘要。所有路径必须在输入清单根目录之下，不允许绝对路径、越界或符号链接。2–8 项资产，每项最多 2000 个会话，单输入不超过既有文件上限，总输入 128 MiB，报告 2 MiB。

## 运行和复验

```bash
python -m evoquant.data_quality --manifest audit-input.json --out audit-result.json
python -m evoquant.data_quality --manifest audit-input.json --verify audit-result.json
```

可直接调用 `evoquant.data_quality.audit(Path(...))` 得到报告字典，或 `run(manifest, report, verify=False)` 写入独立文件。原始输入不会改动；输出文件不可覆盖。格式无效或无法复验时进程退出非零；合法清单完成审计而有数据/兼容问题时仍能生成 `status: "blocked"` 报告，进程成功仅表示审计已完成，**是否可用于通用组合必须看 `eligible_for_generic_portfolio`**。再次复验比较完整规范化报告字节（包括输入摘要和结果），不会刷新原报告。

## 检查内容

- **本地完整性**：核实明确声明的文件 SHA-256，按已有历史 `_build` 和市场解析器从同一已校验字节重建内容寻址 manifest、规范化规则摘要与市场投影。拒绝重复日期、无效时点、价格/成交量/规则格式等问题；现有历史机制要求每根已声明收盘数据不迟于研究截止，而且前一根已声明可用时间必须严格早于下根开盘。来源标签和版本来自调用者，不能证明历史真实版本。
- **范围/日历**：核实每标的已声明首末会话；用单独提供的完整日历对照每个日期及开/收盘 UTC 时点，报告缺失、额外、重复或时间不匹配。按不同资产比较整段日期、UTC 开闭区间；共同日期内额外要求所有资产此前一根已声明可用时间早于最早下一开盘，避免仅凭日期对齐就假定同一时点。此门限有意比通用组合目前仅对齐日期更严格。
- **来源和重复**：显示明确的本地来源/版本与同名来源组，拒绝重复声明的市场/标的/币种身份和两条完整精确比例的经济价格路径。共用数据供应商标签本身不必然表示重复；不同标签也不能证明来源独立。精确全长比例检测不能发现全部部分复制、近似路径、修订、共同风险或伪造身份。
- **通用组合兼容性**：必须共同币种、整数单位一步、精确分币价格增量、最小名义额一分、无额外数量约束、立即现金结算、费用与声明通用 Config 一致、买卖对称费率、252 会话年化约定；每会话不含通用组合无法表达的单边开盘限制或价格带，成交量必须为精确整数，价格为精确分币。明确拒绝 A 股标签，不宣称 A 股 T+1、真实市场结算、交易限额等已实现。即使其他市场声明规则匹配，也只是通用模拟假设匹配而非实际规则认证。评估尚未检查后续组合具体权重/策略清单；实际组合仍需自身结构和风险预检。

报告将 `local_integrity_and_alignment_pass`（本地证据、覆盖与同步）与 `eligible_for_generic_portfolio`（额外满足通用模拟口径）独立表达。资产级 `issues`、`generic_compatibility.blockers` 和组合级 `cross_asset_issues` 含有可解释原因及有界日期列表。官方交易日、历史实际可用时间、真实 vintage、来源真实性、跨资产样本独立性以及可执行性字段始终为未认证。未输出逐价格序列，审计报告仍可能包含用户的本地来源或标的声明，只保留私有使用。

当前没有将此审计作为自动交易或自动转换步骤。需要进一步验证时，先保留独立、受许可的数据来源与历史可用时点凭证；不要使用已消费结果回溯挑选区间，或在看到数据错误后替换留出样本还宣称原试验有效。
