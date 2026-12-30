# CGK 秒级择时与空仓

在 Studio 2 → CGK 进化 → CGK 学习选择「CGK 秒级择时与空仓」，使用 [一档报价 CSV](../../MANAGED_PORTFOLIO.md#秒级盘口回放)，输入训练行数、单边手续费和延迟。要求项目支持的 CGK 1.2.0、1.3.0 或 1.4.0，字段不加引号。每次预算 0–12 组，默认 4 组，可多次推进，0 只复查已有训练记录。完整实验会再次运行隔离后的留出对照。账本为工作区内的 `studio2-managed/learning-seconds.sqlite`，报告另存为 `seconds-study-*.json`。

CGK Design 将盘口买卖量差占比阈值 50%、65%、80% 与动态、3 秒、10 秒、30 秒持有上限组合。超过阈值且价差满足要求才产生买入意向。固定持有上限仍允许止损、盘口反转、断档和风险停机提前退出。成交延迟可能使实际持有更长。CGK 记录每组训练指标、通过与失败，并计算相对于默认参数的成对通过率变化计数。没有调用在线模型，也不自动下单。

EvoQuant 在基础和双倍费用下分别要求至少 10 笔成交、未触发停机、期末无未平仓位、净损益严格为正。成交笔数包括部分成交，不等同于独立交易次数。全部 12 组完成后，按两档中较差的训练净损益择优，并列取 CGK 设计顺序靠前的组合。没有合格者时持有现金，不产生模拟委托。留出数据从训练末笔报价超过 35 秒后开始，以相同初始本金重新运行固定对照及已选方案。留出失败不会从其余候选中重新挑选。训练账本按训练片段、规则版本、手续费和延迟区分，留出结果只写报告。反复根据同一留出结果调整参数会造成过拟合。

## 历史样本验证

使用 2012 年 6 月 21 日 AAPL.XNAS 的 21031 条秒级报价，训练 14000 条，隔离 27 条，留出 7004 条。模拟延迟 1000 毫秒，单边手续费为 1 和 2 基点。全部 12 组训练均触发停机，选择现金，模拟净损益为 0。留出固定对照两档净损益分别为 −100.000729 和 −100.051276 美元，均停机。这一天已用于其他实验，仅作流程回归。详见[完整报告](aapl.json)。

先使用 `examples/seconds_aapl.py` 生成报价文件，再在安装了项目 CGK 可选依赖的环境中运行以下命令。输出文件名需未被占用。

```bash
python examples/seconds_study.py runs/aapl-seconds/quotes.csv runs/seconds.sqlite runs/step-1.json --budget 4
python examples/seconds_study.py runs/aapl-seconds/quotes.csv runs/seconds.sqlite runs/step-2.json --budget 8
python examples/seconds_study.py runs/aapl-seconds/quotes.csv runs/seconds.sqlite runs/audit.json --budget 0
```
