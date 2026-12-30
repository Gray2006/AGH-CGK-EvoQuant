# 持续学习候选的两次事件复核与研究回退

原 `evolution-journal/1` 的单窗历史结果是研究迭代状态。它明确记录 `sessions_after_freeze_clock`，但一次成功（即使分批导入的旧行情，时钟标志为 false）仍可成为旧研究 incumbent。该行为保留以确保历史报告可复算。新增独立 `evoquant.promotion-review/1` 合同，避免把单次或训练回放直接当作较强的候选确认。

## 独立研究复核

- 只读打开同一市场、标的、币种的现有 SQLite 研究日志，检查固定风险、规则、市场资料；绑定原数据和日志内容 SHA-256。逐代用确定性引擎重新运行已冻结训练、评估和待处理候选，而不是信任报告、票数、CGK 输出、摘要、收据自报的收益或决定。复算全部一致才产生复核报告。输入或日志改变则拒绝；不执行引擎以外的用户程序，不改写 SQLite。
- 冻结时间必须不早于训练最后已收盘记录、不得来自未来或倒退；评估首个声明开盘必须严格晚于该冻结时间。旧历史分批回放保留为旧记录，但不作新确认。
- 新评估的任何连续 22 条开/收盘比例形状如果匹配其开始前的任一完整窗口（包括训练、隔离期、先前评估），保守拒绝此事件的确认资格并报告见证位置。从日期、统一价格倍乘和成交量变化不能产生新的经济形状。以共享的外部证据审计精确有理数指纹完成；不声称识别所有近似复制或经济相关性。
- 第一次合格的已冻结挑战者只进入待第二事件复核。下一次独立日期窗口继续实测该**同一固定候选**，即使下一次训练推荐已变化，也不根据留出结果改变它的参数。要求两成本均有成交、净收益超过现金和固定趋势、无风险停机、回撤不超过持有对照；若当前较严候选仍合格，挑战者还需两成本严格收益改善且回撤不恶化。两个不同事件均通过才记为新 `confirmed_research_spec`。重复读或上传同一个事件不增加记录；新数据已到但未完成原日志的成熟验证时，输出等待状态，不擅自补算或保留当前确认资格。风险停机或其他合格条件失效立即回到未确认；之后新成功仅待第二事件。任意不合格的时钟或重复路径也清空确认状态。原交易/模拟账户现金、持仓、订单均未改变。
- 对有原始档案约束的 journal，必须提供实际原 archive 路径和明确 as-of，重建全部市场 CSV/规则、对照已提交的逐次 capture 记录；若仅给 CSV，不计档案证明。训练涉及的任意 capture 声明时间晚于冻结即不准入。档案本身仍只是用户声明的来源，非第三方认证。复核可在没有实际 archive 的情况下解释旧结果，但明确拒绝确认。
- 合成行情即便通过两个事件也仅显示 `simulated_research_confirmed`，声明数据 `locally_research_confirmed` 仅表示本地机制通过。日期不重叠、来源哈希、主机时钟和形状检查都不证明外部真实性、独立性、事前注册、未来收益。全量可改写日志与数据的人仍可能构造另一场自洽实验；此功能不是第三方签名、时间戳服务或实盘授权，`live_eligibility` 为 false。模型调用为零，不自动部署。

## CLI 与 API

先正常使用现有持续学习功能生成日志，不需改现有日志和原报告。提供该日志对应的当前完整原 CSV 与 profile。报告必须保存到全新路径。

```bash
python -m evoquant.promotion_review review --journal ./learning.sqlite --csv ./market.csv --profile ./profile.json --out ./promotion-review.json
python -m evoquant.promotion_review verify ./promotion-review.json --journal ./learning.sqlite --csv ./market.csv --profile ./profile.json
```

对于原 `archive-strategy-learning` 数据，CSV 须为 `archive_learning.convert` 针对同一 profile、完整交易日列表和同一来源生成的原始市场 CSV；另加 `--archive ./market-archive.sqlite --archive-as-of 2024-06-01T09:00:00Z`（as-of 用实际冻结的已获数据时间，而非示例）。复算报告使用完全相同的输入与 as-of。

Python API `review(journal: Path, market: MarketData, *, archive: Path | None = None, archive_as_of: str | None = None)` 及 `verify(journal, market, report, ...)`；保留原合并候选的全部现有接口。新附加报告尚未接入桌面/在线界面。报告只复算给定 journal 当前快照，不是连续监控；在新事件之后重新生成一份，不覆盖原报告。

回归测试用确定人工行情分别复现：原旧行情一次晋升、新审核拒绝；模拟时钟两次合格、第三次失败即回退；统一倍乘旧训练轨迹被阻止；相同事件重读和未完成成熟窗口无法新增确认；修改收益后重新生成内部摘要仍不能通过独立复算。真实本地档案机制回归验证 capture 时钟超出冻结时点以及 capture 标识被修改的拒绝，不涉及实际市场数据或费用。

Studio 2 desktop now provides the advanced strategy action **学习候选晋级与回退复核**. Select the stopped/checkpointed SQLite journal, fixed market CSV and profile, optionally the original archive with its as-of time and a prior review report for replay verification. It saves a new audit report without writing the journal or activating a strategy. This remains desktop-local; no arbitrary journal upload or remote account access is enabled.
