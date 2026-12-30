# 公开历史样本多规则跨年对照

本研究扩展此前四股样本，预先根据非价格元数据固定12只新主板股票、2024开发和2025新评价期，不按收益替换、不把缺失当现金。此工具仅用于非PIT回顾研究，与正式全市场选股和模型晋级隔离。历史可得性、ST及板块归属未被认证。

- 固定基准：5日趋势、20日趋势、相对强弱量比、现金。新策略：上涨趋势中的短期回调、风险调整趋势、样本广度自适应。单期同预算3槽，每两交易日固定一期，使用下一日开盘代理入场、随后开盘代理退出。
- 开发期唯一选定候选；必须同时通过覆盖、净收益、真实闭合次数、计划胜率、双倍成本和优于强基准。未来缺失不替换；每期不足75%连续已知样本，风险策略记未知，纯现金仍为零。若无候选，2025仅展示原冻结基准。
- 结果为固定槽位代理金额的平均净收益，不是累计组合资产或预测；未知槽位使完整周期/全槽均值不成立。此模块任何结果均不自动晋级。

```bash
python -m evoquant retrospective-regimes --manifest study.json --out result.json
python -m evoquant retrospective-regimes --manifest study.json --verify result.json
```
`study.json` 采用 `evoquant.retrospective-regimes-input/1`，并包含 `development_manifest`、`development_sha256`、`evaluation_manifest`、`evaluation_sha256`。两个同目录子清单沿用明确非PIT研究输入。真实输入严格绑定同源12个预登记代码及作者2024/25日历。具体规则见 [先验协议](RETROSPECTIVE_REGIMES_PROTOCOL.md)。
