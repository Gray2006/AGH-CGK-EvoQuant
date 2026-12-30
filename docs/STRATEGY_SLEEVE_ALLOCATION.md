# 策略组合：实测多样性筛选与未占用资金配置

EVO 原 `portfolio-compose` 可以根据已验收训练挖掘排名，从不同原子结构选择 top-k 等权策略袖口。但结构不同不意味着实际信号不同；如果只有一个合格候选，该方式依然可能给它全部袖口投票权。新独立 `evoquant.strategy-sleeve-allocation/1` 用训练期实际行为进行筛选，在不变的同币种组合执行约束内给未占策略容量保留现金，而不是硬凑数量或把未使用预算重新分给唯一候选。

## 配置与流程

输入仍是现有组合研究计划 `evoquant.portfolio-compose-input/1`，使用经过 SHA-256 绑定的每资产训练 CSV、完整挖掘报告、规则配置、声明的后续评估 CSV 路径和 SHA。新增独立 policy:

| 字段 | 说明 |
|---|---|
| `plan_sha256` | 完整规范化组合计划的摘要 |
| `global_cash_reserve` | 明确组合总现金下限目标（`config.max_allocation <= 1-reserve`），不偷偷改变挖掘时用的风险/成本配置；冲突必须按兼容配置重新训练 |
| `asset_cash_vote` | 每资产袖口不可占用的最小现金投票权，正值 |
| `max_slot_vote` | 单个策略袖口最大投票权 |
| `max_active_slots` | 1–3 个活跃候选预设槽，保留一个现金袖口，且不超过原 `top_k` |
| `pool_limit` | 训练排名最多前 8 个 eligible候选，不跨预算继续搜索 |
| `max_signal_overlap` | 共同 ready 日的主动信号集合 Jaccard 上限，默认 0.8 |
| `max_positive_return_correlation` | 共同 ready 日双倍成本净值简单收益的 Pearson 正相关上限，默认 0.85 |

- 逐资产先核对完整训练数据和矿选结果，再用确定性 `verify_mining` 从同一训练价格及配置重新计算全部有限语法候选，拒绝自报排名、数据变化和重复完整比例训练路径。实际连续训练路径在原始和双倍成本下均要有成交、净收益非负、无风险停机；按原训练排名顺序选取尚未占用槽位的候选。两项候选在相同的至少 22 条共同 ready 观察中出现过高主动信号重叠、过高正相关或未知相关性（例如零方差）即不能同时选入。所有信号只用本日开盘前的已完成收盘序列；回报取真实训练期模拟净值，包含各情景成本。Jaccard 和 Pearson 针对每对已选择袖口独立记录，不把陌生或缺失信号算作多样性。
- 固定槽位投票权 = 向下取 6 位小数的 `min(max_slot_vote, (1-asset_cash_vote)/max_active_slots)`；每一个合格候选获得一个槽，不按观察到的持出表现重新选择。未选槽的权重直接留在永远不发出持有信号的现金袖口。如果一项也不合格，就为该资产保留全部现金投票权。严格加总为 1。
- 组合执行保留既有 `fixed`（权重乘投票）、`equal_active`、`inverse_volatility`、`greedy_min_variance` 的同币种资产配置和再平衡规则。新增限制是训练得到的每资产袖口权重和兼容全局现金预算。每次模拟新买入仍遵循现有开盘股数、费用后总/单资产上限、实际前一日量与现金约束；风险止损和锁住的退出沿用原引擎。**这不是始终保证真实现金余额的承诺**：开盘后漂移、停牌或无法退出可导致标记权重超过上限，原引擎仍会明确记录。没有新增实盘账户、订单、货币兑换、杠杆或交易所认证。

使用人工组合示例，旧流程每资产可选三个不同结构，新筛选实际训练回放显示每资产仅一项候选通过两种经验多样性门禁。每资产为这一项分配 0.266666 投票权，现金袖为 0.733334；这里是研究目标投票权，不是直接持仓金额，不证明市场收益。多样性是历史描述，不代表统计独立性、泛化或未来相关性；高保守性可能放弃可用策略，不能为填满槽位而放宽门禁或在同一持出区调整阈值。

## 完整本地使用

```bash
# 既有人工计划（本地数据，仅用于机制演示）
python -m evoquant portfolio-compose-demo --out ./example
python -m evoquant.strategy_sleeve_allocation policy --plan ./example/compose-plan.json --out ./policy.json
python -m evoquant.strategy_sleeve_allocation allocate --plan ./example/compose-plan.json --policy ./policy.json --out ./allocation.json
python -m evoquant.strategy_sleeve_allocation verify --plan ./example/compose-plan.json --allocation ./allocation.json

# 实际预先声明的后续行情可用时，明确进行固定配置评估
python -m evoquant.strategy_sleeve_allocation evaluate --plan ./example/compose-plan.json --allocation ./allocation.json --out ./evaluation.json
python -m evoquant.strategy_sleeve_allocation verify-evaluation --plan ./example/compose-plan.json --allocation ./allocation.json --result ./evaluation.json
```

可在任何评估文件未到/存在时生成完全相同的训练分配报告，绑定其**声明路径及 SHA**，不打开也不 stat 评估文件；因此此阶段不声称评估日期、数据已核验。评估显式动作独立复算原分配，然后读取并验证实际后续文件 SHA、所有评估日期必须严格晚于全部训练的最大截止、交易日对齐由原组合引擎验证；需要至少 22 条和完整预热。若评估与任一训练或其他评估精确重复完整比例路径或任意连续 22 条同形开收盘窗口，拒绝后续结果，防止统一缩放/改日期把旧轨迹当新证据。此防护故意保守，不检测所有相关、近似或短窗口重复。评估只在临时私有目录制作冻结输入副本，原输入及日志不变，并以原始/双成本、同风险等权基准的四个现有组合回放产生结果。独立报告复验重跑而不是信任摘要，不覆盖既有报告。

新的报告与复算不是可信外部时钟或第三方事前注册，也不自动生成策略晋级证据或独立样本显著性。若要求一份真正冻结的前瞻研究，保存此分配和输入摘要于独立受托存储并获取后续数据之外的时间认证。不上传私有数据，不运行网络行情、账户或任何模型调用。

API `default_policy(plan: Path)`、`allocate(plan, policy=None)`、`verify(plan, report)`、`evaluate(plan, report)`、`verify_evaluation(plan, allocation, result)` 可直接供现有软件研究工作台引用；详细项目表由 `allocation.assets[*].checks`（接受/拒绝理由及成对指标）与 `sleeves`, `cash_vote`, `maximum_asset_target_if_all_votes_on` 建立。既有 `portfolio-compose/1`、既有组合执行、现有 UI 均未修改。
