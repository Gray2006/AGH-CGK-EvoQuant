# 胜率与授权教师蒸馏研究（桌面候选）

## 为什么做

- [幻方量化公开介绍](https://www.high-flyer.cn/fund/) 描述使用丰富数据源与神经网络研究市场。本项目借鉴**研究流程**，
  不掌握其私有训练数据、模型参数、交易策略或真实收益，也不声称复现幻方。
- [Microsoft Qlib（论文）](https://arxiv.org/abs/2009.11189) 与 [官方 MIT 开源项目](https://github.com/microsoft/qlib)
  提供数据、信号、组合和验证分层的参考。此处从零编写轻量学生，不复制 Qlib 代码，不默认加入其依赖。
- [Hinton 等，知识蒸馏](https://arxiv.org/abs/1503.02531) 启发用教师软标签和真实训练标签联合学习；
  [Gu、Kelly、Xiu，机器学习资产定价](https://www.nber.org/papers/w25398) 提示比较非线性与线性模型；
  [Bailey 等，回测过拟合](https://escholarship.org/uc/item/4w1110bb) 与
  [Hansen 等，模型置信集](https://doi.org/10.3982/ECTA5771) 提醒比较策略、保留失败和未决证据。
  没有声称实现论文的完整 CSCV/PBO 或 MCS 统计程序。

## 目标与固定研究规则

只研究普通沪深主板；使用既有开盘代理：决策日收盘信息，下一会话开盘尝试买入，下一可定义 T+1 开盘尝试卖出。
采用既有整手、涨跌停、佣金、印花税与滑点的保守**声明式代理**，非真实成交。训练目标为双成本代理平仓净收益大于零；
无法入场产生零收益，不算盈利；未知或无法退出不当成获胜。固定每决策日五个计划槽位，既显示计划胜率下/上界
（未知未决的影响），也显示已平仓胜率、平均队列净收益、缺失会话和未结算槽位；不将少做交易冒充胜率上升。

按时间分离训练/校验/留出，间隔两会话避免跨边界标签。训练中再做两次按时间向前交叉拟合，
每个教师仅见此前已成熟的标签；线性分类和固定秩特征交互分类作教师，线性学生以固定 50% 真实训练标签、
50% 教师软标签拟合。各模型固定训练预算，不接模型网络接口。与同架构硬标签基线、双教师集成、
既有净收益回归和固定因子对照。所有排序先锁定同一全体可用特征，再核对未来结果。
每个校验/留出阶段检查原成本和双成本；至少 95% 预定日期合格、全计划槽位完整、净收益正且不低于所有对照、
计划净盈利胜率严格优于所有对照；20 个可比较日期后另做固定三观察日区块重采样（2,048 次，
尾部阈值 0.05/16 用于保守敏感性诊断），下界不大于零拒绝。不是统计显著性或独立市场泛化证明；
合成数据和未独立核验第三方来源永远不能通过声明历史门槛。即使通过也不会自动晋级或下单。

## 可授权外部教师（Qlib、用户既有量化项目等）

只接受用户合法授权的**本地输出**，不请求私有 API、账户、模型权重，不复制私库到公开 EVO。代码许可并不自动授权
行情、预测输出或模型蒸馏；必须分别确认数据与输出可用于本研究。先运行不带教师的报告：

```sh
evoquant winrate-distillation --manifest manifest.json --roster roster.csv --bars bars.csv --out internal.json
```

训练成功时，报告 `training.teacher_training_keys` 每行是 [决策日, 证券代码, 允许最晚的成熟训练标签日期, 当前特征SHA]；
`training.teacher_training_keys_sha256` 绑定请求。外部模型须在每个指定前向折仅使用当时已经成熟的训练数据，
只输出这组训练预测，禁止校验/留出预测进入学生训练。输入格式：

```json
{"schema":"evoquant.teacher-score-export/1","target":"double_cost_t1_net_positive",
 "source":"项目名和固定模型修订版本","authorization":"owner-authorized-output",
 "training_keys_sha256":"从训练报告复制实际 SHA",
 "rows":[{"decision_date":"2024-02-01","symbol":"600001","score_as_of":"2024-02-01T10:00:00Z",
          "training_label_through":"2024-01-30","score":0.65}]}
```

示例仅展示格式，实际 rows 必须完全覆盖对应请求，不得添加、漏报或重复。支持具体输出许可 MIT / Apache-2.0 /
BSD-3-Clause / owner-authorized-output 的明确声明。报告校验日期和绑定，但无法证明外部模型实际训练数据、
权重来源、输入可用时点及真实性；因此外部来源标为未独立核验，不自动批准。外部分数仅用于训练期软目标，
学生运行无需连接外部教师。

可选独立教师示例（需要另行在研究环境安装 scikit-learn，不影响核心/桌面运行时）：

```sh
python examples/sklearn_teacher_export.py --manifest manifest.json --roster roster.csv --bars bars.csv --out teacher.json
evoquant winrate-distillation --manifest manifest.json --roster roster.csv --bars bars.csv --teacher teacher.json --out student.json
evoquant winrate-distillation --manifest manifest.json --roster roster.csv --bars bars.csv --teacher teacher.json --verify student.json
```

示例实际使用 [scikit-learn HistGradientBoostingClassifier](https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingClassifier.html)
（[BSD 3-Clause](https://github.com/scikit-learn/scikit-learn/blob/main/COPYING)），两个固定前向折，仅生成训练期预测。
并非 Qlib 或幻方的实际模型。桌面 Studio 2 → 策略工坊高级操作「策略蒸馏与净盈利胜率对照」选择相同文件，
表格显示各臂两个阶段和两种成本；完整报告保存在工作区，显式复验不覆盖原文件。

## 冻结合成试验（非真实市场）

110 个声明日 × 40 个人工证券；分轮按既定规则，训练 2,080 个已知成本代理，两个前向折
共 1,240 个软标签。使用本地 scikit-learn 1.8.0 实际训练 1,240 个独立树教师分数，非固定假分数。
留出 22 个决策日，固定 110 槽：学生原成本/双成本净盈利胜率均 86.36%，固定因子为 60.00%，
但同构硬标签/内部教师集成/预期净收益基线也是 86.36%。加入真实树教师后净收益队列均值
原/双成本分别 1.4478% / 1.1501%，并未超过仅内部教师学生对应 1.4491% / 1.1513%。
未达到严格胜率提升门，不晋级。没有任何真实证券行情、券商账户、外部模型服务或训练费用。
下一步需独立授权真实校验样本与预注册新策略，不能在同一留出上改参后再宣称样本外提升。

[冻结合成试验机器可读回执](evaluation/winrate-distillation-pilot.json)包含精确输入、教师输出与最终报告哈希、
逐臂两阶段/两成本摘要以及配对诊断。添加配对诊断后重新计算，训练权重和全部冻结排序/成交记录逐字节语义一致。
