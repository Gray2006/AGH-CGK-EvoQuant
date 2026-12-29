# USDT 线性永续合约离线研究

本模块参考 [VPS](https://github.com/Gray2006/VPS) 公开的横截面因子、波动率风险预算及复盘经验，独立实现 EvoQuant 模拟，不引入其交易网关、后台服务、凭据、私人数据或真实订单。仅为研究模型，不证明收益或可交易性。

## 运行

```bash
python -m evoquant swap-demo --out runs/swap-input.json
python -m evoquant swap-research --manifest runs/swap-input.json --out runs/swap-report.json
python -m evoquant verify-swap --manifest runs/swap-input.json --report runs/swap-report.json
# 可选 CGK 1.2.0，分次写训练门禁回执
python -m evoquant swap-learn --manifest runs/swap-input.json --report runs/swap-report.json --db runs/swap-learning.sqlite --budget 1
python -m evoquant swap-learn --manifest runs/swap-input.json --report runs/swap-report.json --db runs/swap-learning.sqlite --budget 6
python -m evoquant swap-learn --manifest runs/swap-input.json --report runs/swap-report.json --db runs/swap-learning.sqlite --budget 0
```

生成的三条 120 根 **人工小时行情** 是机制测试，不是真实合约价格。桌面「12 合约研究」可导入完整清单，或留空运行演示，显示训练/固定留出及双倍成本、回撤、成交、换手和标的归因，历史目录可独立复验。CGK 仅记录已复算、无留出数据的布尔训练门禁，支持预算/去重/完整审计，不修改候选或调用模型。

## 输入契约

生成示例清单后可查看全部字段。必须自行提供有权使用的、同一来源版本明确的历史数据，且不上传账户、密钥或私人记录。

- schema `evoquant.linear-swap-input/1`；只支持明确声明 USDT 线性合约，2–8 项资产、24–1200 根连续同步 bar、1–6 个预声明候选。币本位/反向合约、跨币种、跨日历、缺失 bar 和未声明市制拒绝。
- source、vintage、as_of 明确标注；bar_seconds 为 60–86400 秒。每根 bar 开盘、收盘和实际可用时间是 UTC 秒；收盘定义为开盘+周期−1 秒，可用不早于收盘、严格早于下一开盘，且不晚于截止。相同归一化价格、数量、资金费率、交易状态路径换名不会成为另一独立资产。以上是输入声明，不证明数据供应商真实历史可用时点。
- 每标的提供 symbol（`...-USDT-SWAP`）、tick（价格步长）、lot（合约数量步长）、multiplier（每张合约基础币数量）。价格必须符合 tick、OHLC 合法；volume 单位为合约张数；tradable 代表开盘时已知的可成交状态，不可交易时量必须为零。每根 bar 明确 funding_rate，包括无资金费事件时的字符串 "0"。资金费在本 bar 开盘对之前持有的仓位按该开盘标记价结算，不要求预测未来费率。全部数值使用十进制字符串，最多八位小数。
- config 全字段固定：起始模拟资金、声明杠杆与总/单标的名义额度上限、单次风险预算、ATR 倍数、成交费/滑点、维持保证金、模拟强平额外费用、日亏、总回撤、UTC 日换手与开仓限额、上期可成交量参与率、连亏暂停门槛及 bar 数。默认只是人工测试参数，不是推荐配置或任何交易所费率。

## 执行、风控和复盘

收盘完成后计算过去 n 根动量和真实波幅 ATR；比较同期横截面中位排名，平局不按字母强选。候选为动量、反转、动量与低波复合；唯一最高/最低分给方向，平局留空，下一开盘才模拟成交。信号用之前已经可用的完整数据，开盘估值和交易状态、此前完成量用于下单能力模型。只有账本模拟，不发送订单。

同一 Decimal 账本管理多空、合约面值、开仓保证金、已实现/未实现盈亏、费用、资金费与持仓；独立影子持仓和现金逐事件、逐 bar 复算。按 ATR 距离及两边估算成本限制单笔名义量，并用总/单仓名义、现金/保证金、日累计换手及 prior volume 再限制；不会因低波动自动把杠杆无限放大。退出优先且可部分成交，不因入场预算卡住退出；触发后的未退出仓位继续尝试，不捏造成交。以完成收盘的峰/谷和下一开盘观察移动止损；累计回撤停新仓、当日亏损停止本 UTC 日的新仓、单标的净额连亏暂停新仓，已有持仓仍管理。维持保证金只在已观察开盘/收盘检测，触发后锁住退出意图，在可成交开盘尝试退出、记录额外费和未完成仓。盘中可能更早强平、穿仓或无法平仓；无实际强平时序、维持保证金档位、强平引擎、盘口及资金费真实发布时间验证。不保证最多损失多少，不把盘后标记权重超限伪装成可即时处置。

输出逐笔成交及拒绝、逐 bar 权益/保证金/仓位、标的毛利、费用、资金费、未实现与净贡献；净额=已实现毛利+未实现+资金费−手续费。滑点已计入成交价格，不重复扣除。换手为全部成交名义额（买卖两侧均计）/初始资金，费用占初始资金另算。去除最大正贡献的敏感度只是同一组合的算术归因，不是排除该资产后重跑的因果反事实。退出可超过入场换手预算，价格变化后的仓位超限单独计数。末尾持仓按最后完成收盘估值，不假设已成交平仓。

每个候选只在前 train_bars 训练阶段计算原与双倍成交成本（手续费与滑点，资金费和模拟额外强平费用按原声明）。两种情景均非负、无总停机且非零成交才能入选，按较差训练净收益与回撤排序；无候选用现金。留出时资金/持仓/信号预热重置，只评估训练胜者。报告绑定全部清单、独立训练范围、训练证据摘要和限制；复验逐字节比较整个报告。留出仅为本地探索，不等于外部独立事前注册或真实收益。不得使用留出反馈修改已有训练回执。

## 多时段固定留出

```bash
python -m evoquant swap-window-demo --out runs/swap-window
python -m evoquant swap-window-study --manifest runs/swap-window/manifest.json --plan runs/swap-window/plan.json --out runs/swap-window/report.json
python -m evoquant verify-swap-window --manifest runs/swap-window/manifest.json --plan runs/swap-window/plan.json --report runs/swap-window/report.json
```

同一 Decimal 撮合及训练筛选，新增 `evoquant.swap-window-plan/1` 清单，绑定完整输入规范 SHA-256，`holdout_ends` 为 2–8 个独立留出段末端索引（不含该索引，全部覆盖训练后数据，每段有足够独立预热）。仅在训练选择一次，没有合格候选全部现金；逐段重置资金、信号、持仓及风险状态并原/双成本分析。只有实际非零成交、不触发停机、两种成本均正收益的所有窗口才过局部门槛；不是收益承诺或统计独立性。桌面「12 合约研究」多时段按钮可读取固定计划、显示各段和末段归因并重放；该研究不写入 CGK。不改变已有单段报告契约。
