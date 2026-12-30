# 全市场行情与板块的逐日数据入口

`evoquant market-archive` 为 [A股全市场扫描](MARKET_SCAN.md) 提供轻量、可重启的本地数据归档。可由 GrayQuant、VPS、行情软件或已授权的数据服务导出每日原始行情及独立时点名单，自动完成数据规格转换、质量检查、逐日冻结及扫描。归档和模型均无大模型 Token 消耗，也不会连接真实证券账户。

## 每个交易日仅追加一次

```bash
evoquant market-archive init --db daily.sqlite --kind sample --scope mainboard --source "实际行情源及版本" --roster-source "证券名单/板块来源"
evoquant market-archive append --db daily.sqlite --session 2026-12-29 --captured-at 2026-12-30T01:00:00Z --roster roster-day.csv --bars bars-day.csv
evoquant market-archive status --db daily.sqlite
```

时间为实际获得/归档的数据时间；示例仅说明格式。每日文件表头见扫描契约，日期、板块成员与供应商发布 UTC 时点必须明确。公开收盘数据不能被事后标为盘中已知。完整行情覆盖必须由独立名单对照判断；样本不能声明真实全市场。数据库中的每个每日捕获保存原始规范化字节、捕获时点、前一链哈希及本次回执；事务先核对完整前缀，再追加。崩溃重启后相同字节与捕获时间可安全重试，修订同日/乱序或损坏拒绝，不重写历史。哈希链用于本地一致性，不是第三方签名；完整恶意重写需另行独立锚定。

## 接行情软件导出的 CSV（字典映射而非猜字段或单位）

原始行情可带其它列，但必须含日期、代码、开高低收、成交量、成交额、发布UTC这几个实际字段。涨停价不知道就留空，不猜固定涨幅限制，也不降低模型质量要求。示例 `mapping.json`：

```json
{
  "schema": "evoquant.market-vendor-map/1",
  "columns": {
    "session": "日期", "symbol": "股票代码", "open": "开盘", "high": "最高",
    "low": "最低", "close": "收盘", "volume": "成交量", "amount": "成交额",
    "upper_price": "实际涨停价", "available_at": "发布UTC"
  },
  "volume_unit": "lots100",
  "amount_unit": "yuan"
}
```

`volume_unit` 为 `shares` 或 `lots100`，`amount_unit` 为 `yuan` 或 `thousand_yuan`，按上游**实际说明**选择。upper_price列可映射为 null。无日期/时点的普通实时快照不能当成已结束日线。支持沪深北交易所前缀但验证代码一致；拒绝地址不明的代码、重复/跨日记录、非法单位、无效数字。空/零报价不填零，记缺失并计入覆盖。原始供应商文件与映射均绑定SHA，归档只存规范化报价和源哈希，保留原始上游文件以供重新转换。

```bash
evoquant market-archive append-vendor --db daily.sqlite --session 2026-12-29 --captured-at 2026-12-30T01:00:00Z --roster roster-day.csv --vendor quote-export.csv --mapping mapping.json
```

## 连续研究与导出

提供独立的、有来源的**完整交易日历数组**（11—120个日期，ISO字符串按时间顺序），严格检查区间内捕获是否匹配日历，不能默默跳过漏采交易日、将后来捕获的记录用于更早的as-of。最多366个归档交易日；每次扫描120日、每个输入80万行，4 MiB单日规范化文件、16 MiB原始供应商文件。导出文件夹不覆盖现有，最后写 manifest；中断后无有效完整清单，需使用新目录重试。

```bash
evoquant market-archive scan --db daily.sqlite --calendar sessions.json --as-of 2026-12-30T02:00:00Z --out result.json
evoquant market-archive export --db daily.sqlite --calendar sessions.json --as-of 2026-12-30T02:00:00Z --out scanner-input
evoquant market-scan --manifest scanner-input/manifest.json --roster scanner-input/roster.csv --bars scanner-input/bars.csv --verify result.json
```

实际CLI归档扫描与同一规范化输入直接扫描结果字节一致。原软件内「策略工坊」的全市场选股可直接选导出的三份文件。用户本机或授权AI可顺序采集及追加，不需要再写处理字段的脚本。

**尚未完成的供应商验证**：本模块是明确的本地/上游数据导入接口，不声称已联网取得完整全市场、认证实时源或独立历史指数/概念成分；没有保存密钥，没有连接下单服务。公开行情接口经常更名、字段变动或限流（参见 [AKShare 官方项目接口说明](https://github.com/akfamily/akshare)）；上线前应对照源端时间、市场日期、真实限价字段和独立名单，用授权完整数据跑联合回归，再决定是否开放真实概率。禁止把当前股票池、事后回填的行业或前复权价格包装成独立历史全市场样本。
