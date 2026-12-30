# 历史行情驱动的模拟账本

从 `history-import` 或明确选择的 `history-sample` 生成只读、内容寻址的行情快照；确认原行情、规则、市场投影及来源摘要。真实声明的输入还必须提交单独来源的完整交易日历（`market,instrument,currency,date,open_at,close_at`）。工具能比较日期和 UTC 时点，不会证明用户填写的可用时点或行情历史版本真实。

## 运行和恢复

```bash
python -m evoquant paper-history --folder runs/history/SNAPSHOT_HASH --calendar sessions.csv --db runs/history-paper.sqlite --create-only --strategy trend --lookback 5 --max-sessions 17
python -m evoquant paper-history --folder runs/history/SNAPSHOT_HASH --calendar sessions.csv --db runs/history-paper.sqlite --strategy trend --lookback 5 --max-sessions 256
python -m evoquant paper-history --folder runs/history/SNAPSHOT_HASH --calendar sessions.csv --db runs/history-paper.sqlite --strategy trend --lookback 5 --max-sessions 0
```

- 首次使用 `--create-only` 严格新建，已有账户即拒绝（旧 CLI `--create` 保持允许创建或继续的兼容语义）；Studio 2 新建按钮使用严格模式。继续时必须保持同一快照、日历、策略和风险参数。已有普通手工账本不能混入；绑定历史账本也不能接受普通 `paper-apply`。
- 全量市场模拟器按上一已可用收盘信号在下一开盘执行，前一会话成交量约束和声明市场规则、成本、风险限制保留。历史桥重新从原始历史字段核对信号实际声明可用时间严格早于开盘，而非默认为收盘即获知。
- 用独立纸面账本对每个会话重新核对持仓、可用及未结算资金、现金和收盘权益；撮合部分或拒绝信息保留于市场报告，只有实际模拟成交才转换至纸面账本中的完整成交事件。未成交订单不伪造成成交。
- 全计划预检通过后，按完整会话组（每组推进时钟、可选提交与成交）在 SQLite 单事务中续跑；验证已有事件必须是严格完整会话前缀。重复启动无额外成交，最终摘要与不中断一致。
- 每次最多 256 会话，0 只复验、不新增事件。中途不输出完整未来收益指标。原生桌面「08 历史模拟」支持创建、继续、复验及显示已完成会话。默认无 CGK/LLM 调用。
- 目前是固定样本离线模拟，预检会计算整个冻结计划，不是实时逐笔订阅，也不把结果当作交易信号。继续新快照需新账本；未支持动态追加行情、持久实时行情订阅或复权。单标的、单币种、每会话最多一笔模拟成交。必须保证每手价格及价格增量可精确表示为整数最小货币单位；原始加密货币分数量夹具不符合这一条件，拒绝而非四舍五入。声明 A 股、港股和美股夹具通过机制验证，不代表真实全市场规则认证。

## 实际公开历史样本验证（仅机制）

2026-12-29 使用项目既有 Plotly AAPL 原始样本（固定 SHA-256 `24c7604edfd5afe862ddb9f9535e2fd7351f43711bfc442bca52055e15e37bcd`），2015-03-02 至 2015-04-30，共 43 个交易日。未将行情或数据库提交仓库；该样本是后来取得的历史数据，项目假设收盘后一小时可用，无法证明当时可取得完全相同的数据版本，未处理分红、拆股及全市场历史规则。

独立生成的日历以 Nasdaq [2015 Good Friday 公告](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2015-36)、[正常开收盘时段说明](https://nasdaqtrader.com/content/ProductsServices/Trading/Crosses/fact_sheet.pdf) 和 [2015 夏令时公告](https://www.nasdaqtrader.com/TraderNews.aspx?id=dtn2015-4) 为依据，通过 IANA `America/New_York` 时区转换 UTC，不使用历史价格行或样本转换器生成。详见 `examples/aapl_2015_calendar.py`（系统需提供 IANA 时区数据；没有时可按官方日期独立提供 CSV）。

```bash
python -m evoquant history-sample --cache runs/aapl
python examples/aapl_2015_calendar.py runs/aapl-calendar.csv
# 从第一步的 JSON 取 folder，代入上述三条 paper-history 命令
```

同一固定配置（趋势 5 日、初始金额 10000、声明费用及默认风险参数），先运行 17 会话，再新进程续跑到 43；另建独立账本一次运行，完整状态、头摘要及最终指标完全一致。复验运行新增事件为 0。16 个模拟委托、14 个模拟成交、71 个持久事件，逐日对账 43/43，零模型与零 Token。

- 历史快照：`6bae642992ea0084cbf63fdb7d0144ef2b5ad83b0e2236c2a412a59c6638dbec`
- 独立日历 SHA-256：`6956a4a471bdcbb3db35ac3a326fc3df9afb1b80aaa6676fb8c65494c91d985a`
- 账本头：`9c653cd48b6e4e1a1c129febe49687fd3755fe2378f89b0c5f5ba08bac5b2db3`
- 最终状态 SHA-256：`c8699215434988004d701c74a48e57d9853f30db1f9f31825072a28ce8e3630b`
- 冻结绑定：`43fd39506c7ff68088475858e4bf5ab6b50964364bb0be947bd48b4ca4a7adfc`

此小样本用于验证数据、时间、会计和重启机制，不是留出盈利检验，不提供投资建议；没有实盘成交、账户资金或交易凭据。

## 已推进区间的行情提示

Studio 2 历史模拟盘和 `paper-history` 在创建、续跑和只读复验时输出 `observed_quality`。统计只覆盖已对账的交易日。尚未推进时为 null。最大声明延迟按数据源给出的可用时间减收盘时间计算，单位为秒，不代表网络实测延迟。

模拟盘与策略族学习共用 [日线检查规则](STRATEGY_DSL.md#策略族学习前的日线检查)。模拟盘给出提示，保留原始成交及账本复验逻辑。遇到跳变，先核实复权、拆股和数据源修订。股票的最长日历间隔包括周末和假日，缺失交易日仍应通过独立交易日历检查。

## 桌面长期模拟可靠性验收

独立合成夹具对沪深、美股、港股三种**声明式机制**各回放 520 会话（合计 1,560，会话原始价格全为人工数据）。
按 127/256/137 与 256/256/8 两种分轮路径核对完整账本、最终指标、逐日对账；完成后重复续接新增为 0。
另一 120 会话夹具在实际独立进程中写入 SQLite 事务但尚未提交时强制退出，再打开账本确认原 19 会话
完整前缀未变，续接到 120 与独立参考账本完全一致。两窗口同时严格创建同名账户只有一个成功；
Studio 2 拒绝重复新建和超出 256 的单轮输入。以上只验证软件的会计、时序与恢复机制，
不是实际市场日历、收益或执行能力的认证。
