# 多教师组合与真实历史单资产研究

在既有单教师契约以外新增可选本地组合契约 `evoquant.teacher-bundle/1`，
接受 2–4 个合法授权教师，每个仍遵守[原训练预测契约](WINRATE_DISTILLATION.md)。
拒绝重复来源或完全相同分数向量。训练内的第一折等权，第二折只用前一折成熟的标签计算日期平均 Brier，
高相关教师组内等权，组间可靠性权重和等权收缩；两层时序隔离、同样数据等权学生并列对照。
不会因为增加教师数量就假设学习效果提高，外部源声明未独立核验也不允许自动晋级。

```sh
python examples/sklearn_teacher_bundle.py --manifest manifest.json --roster roster.csv --bars bars.csv --out bundle.json
evoquant multi-teacher-fusion --manifest manifest.json --roster roster.csv --bars bars.csv --teacher-bundle bundle.json --out fusion.json
evoquant multi-teacher-fusion --manifest manifest.json --roster roster.csv --bars bars.csv --teacher-bundle bundle.json --verify fusion.json
```

可选研究示例实际使用 scikit-learn 的 HistGradientBoosting、随机森林和 GaussianNB；
核心与桌面运行时仍不依赖 sklearn，不请求第三方服务。桌面策略工坊高级「多教师可靠性融合与胜率对照」。
详细规则见[预登记](MULTI_TEACHER_PROTOCOL.md)，独立112人工日×48股、训练2592条、OOF 1536条/每个外教师；
留出22日，双成本计划胜率融合学生31.82%，等权31.82%，硬标签27.27%，
平均队列净收益仍为−0.7433%。原成本胜率36.36%低于固定因子38.18%；两阶段门槛未过。
[机器回执](evaluation/multi-teacher-fusion-pilot.json)保留负面结果。不能把合成或高胜率单项作为真实收益证明。

## 独立真实数据代理研究

独立范例 `examples/spot_teacher_backtest.py` 在另有 sklearn 的研究环境训练实际五教师，
使用既有 EVO 引擎验证单资产时间序列；[2024 固定协议](SPOT_TEACHER_BACKTEST_PROTOCOL.md)及
[2025 独立阈值协议](SPOT_TEACHER_CALIBRATED_PROTOCOL.md)分开，不把同一留出调参再当样本外。
来源为 [Open Prices 固定 Zenodo 数据快照](https://doi.org/10.5281/zenodo.24342126)（CC BY 4.0）。
按逐笔链上 UNI/USDC 池真实成交日聚合、原/双声明成本、上一日参与量上限。当前只接受这两个明示真实期间
或人工夹具，未获得合法、完整点时名单的沪深数据，不把 DEX 代理说成 A 股或已实际下单。
2024 和 2025 冻结学生均未产生交易，因此没有可估计胜率，未达盈利研究要求。
2025 新校准规则在训练内部即拒绝所有候选阈值；不强制频繁交易来冒充策略胜率。
原始数据、完整私有实测报告和来源证明另存，公开仓库仅保留代码与方法。

桌面高级「真实历史单资产模型执行复验」选择本机 CSV 与上述冻结模型报告，
不需要 sklearn 即精确复算整份执行回放，展示各臂收益、风险、费用和完整平仓周期。
该动作**仅复验冻结权重的引擎输出**，不独立证明权重训练、来源真实性、实际成交价格或收益。
配套独立组合功能：[逐资产和按月盈亏归因](PORTFOLIO_ATTRIBUTION.md)。
