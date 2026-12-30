# 公司分析评估（本地时点快照）

## 输入和按钮

公司分析页选择一个 UTF-8 JSON（1 MiB 上限），使用 `analyze_company_file(path)`。
`examples/company_analysis_synthetic.json` 是完整人工演示，不代表上市公司或实时报价。
输入 `schema=evoquant.company-input/1`、`dataset_kind=authorized_local` 或 `synthetic`。
用户须有权使用并提供有据可查的历史资料，来源、时点只是输入声明，并未联网验证。
单位统一为公司申报币种的基础货币单位（非千元/万元）和股份数；不自动汇兑。
财务与价格分别应来自相同证券及可比合并报表口径；股数须为价格时点的总普通股数，价格须为未经复权的相同证券收盘价；多股类/跨市场不能直接用单一价格乘总股数。

- 公司资料：symbol/name/exchange/currency/source/available_at（已知的历史公司资料，而不是把现在公司名称回填到过去）。
- as_of、available_at、observed_at 皆要求带时区的 ISO 8601 时间戳，内部转 UTC；如只知公告日期，保守用该日期当地结束后的时点，不假设盘中可用。
- annual：最多 100 条；每条 period_start/period_end（350–380 天的一整年）、available_at、currency、source。财务金额支持 JSON numeric 或数值字符串；不传即缺失。
- revenue/net_income/operating_income/interest_expense/assets/equity/total_debt/cash/operating_cash_flow/capital_expenditure：有息债务而非全部负债，利息费用与资本开支用正数。不能把公告内净利同比变化直接 当作原始利润。
- market：最多 500 条；observed_at/available_at/currency/source/close_price/shares_outstanding。
  available_at 是本条行情与股数两者都可用的时点，不得套用未来股数。
- 同一财年以截止时点之前最后可用的完整记录为准；更正须作为新的快照，未提供字段不从旧版填补。
- 同比仅在上一年与本年度连续时计算；未来公告、未来价格、未来修订不参与计算。无有效数据或非正分母为缺失或不适用；不补零。
- 550 天财务陈旧、7 天行情陈旧是日历天研究提示，不是交易所更新保证；陈旧值保留但清楚标记。

## 输出和 UI 对接

`evoquant.company-analysis/1` 返回 company/as_of/annual/previous_annual/market、财务和行情日龄以及 warning。
15 项指标按成长、盈利、杠杆偿债、现金流、估值行情分组；每项有 label/unit/formula/value/status/detail。
ratio 为小数，显示时乘 100%；multiple 为倍数。ROE/ROA 使用期末权益/资产（不是常见平均额口径）。市盈、市净、市销均以最新已知年度报表及快照市值为基础，非 TTM 或预测。
stock profile、数据口径、可用时点、公式及缺项应与结果同时显示；不提供综合投资评分、目标价、建议动作或收益承诺。
`render_company_analysis(report)` 返回安全转义的无脚本 HTML section，可用于现有单窗口报告区，或由 Studio2 使用普通 JSON 报告。
建议 Studio2 action key `company-analysis`，tool `company`，必填文件字段 `company_input`，JSON 输出及元数据使用已有工作区和证据机制。

公司资料可选 `industry`、`business_summary` 与 `financial_scope`（申报者明确口径；不自动校验不同报表口径）。五项研究关注提示分别针对收入下降、年度亏损、非正权益、负自由现金流和低于1倍的利息覆盖；缺失或过期独立标记，未触发并非低风险。命令行：`evoquant company-analysis --input <JSON> --out <report>`，使用 `--verify <report>` 可复算。可选 `--selection-context`、`--allocation-context` 附加原报告，只显示匹配证券和来源摘要，不复验原报告、不混合评分、不触发调仓。

公司页另可明确指定已导入的本工作区报价缓存标识和来源（例如 `default` 与 `local:source`），按明确沪深证券身份读出独立当前缓存快照、新鲜度和时间；只支持明确标识 SSE/SZSE（或 SH/SZ）、CNY 的主板。不会发出网络请求、用当前报价回填报告历史估值或触发资金调度。
