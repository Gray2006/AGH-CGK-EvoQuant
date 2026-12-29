# 市场规则来源与数据适配边界

查询日期：2026-12-29。以下为交易所/监管机构官方入口，用来设计版本化输入字段，不是交易建议或完整合规清单。
适配器目前**没有下载真实行情或自动配置交易所费率**，仅接受有权使用的本地输入。四类市场的内置例子都是人工机制测试。

| 市场 | 官方参考 | 对适配设计的启发 |
| --- | --- | --- |
| A 股 | [上交所 2026 年交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)；[科创板交易投教问答](https://edu.sse.com.cn/tib/qa/) | 不同板块、申报方式和时期不能使用同一数量/价格约束。官方科创板投教示例说明最低申报量与数量递增可以是两个不同参数。 |
| 美股 | [SEC 缩短证券交易结算周期合规指南](https://www.sec.gov/investment/settlement-cycle-small-entity-compliance-guide-15c6-1-15c6-2-204-2) | 大多数适用券商交易自 2024-05-28 采用 T+1 标准交割；仍须区别例外、账户资金可用与实际交易日。 |
| 港股 | [HKEX 证券市场交易操作](https://www.hkex.com.hk/Global/Exchange/FAQ/Securities-Market/Trading/Securities-Market-Operations?sc_lang=en)；[结算周期转型](https://www.hkex.com.hk/Services/Settlement-and-Depository/T1-Settlement-for-the-Hong-Kong-Cash-Market?sc_lang=en) | 整手与碎股按具体证券、有效期和交易制度核对，不能默认所有港股同手数。当前香港现金市场为 T+2，港交所页面提出计划于 2028 下半年实施 T+1，仍取决于准备和批准；不能提前应用。 |
| 加密现货 | [OKX 官方 API 文档](https://www.okx.com/docs-v5/en/)（公开产品元数据说明） | 产品数量增量 lotSz、最小量 minSz、价格精度 tickSz 等应从对应产品及有效期取得；不是全市场固定费率或参数。 |

统一契约 v2 将最低买卖申报量与数量步长拆分，允许显式声明最大申报规模与低于最低量的完整退出策略。
它不等于全面实现上述四个市场监管规则；真实价格档位、公告日/公司行为、交易日历、实际券商费用、
特别板块规则、订单时点、账户交割与可用资金须逐项独立核实。未知状态应拒绝模拟适配。
历史研究应使用相应时期有效的规则版本，不允许将当下规则直接覆盖旧时期。

下一步真实行情验证需要可确证历史时间和授权使用的本地数据，不能因为网页可查看就推定具有下载、再分发或交易许可。
报告必须区分示意机制、真实历史回测、持续模拟与实盘；当前仅前者得到测试。
