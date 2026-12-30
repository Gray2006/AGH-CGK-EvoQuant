# 美股日线轮动与因子检验

结论为暂不采用。扩展训练窗的三种候选在每轮双倍成本下都亏损，实际筛选结果三次均为现金。下表列出强制运行的固定策略诊断，未将它计入入选组合。每个窗口独立从 10 万美元现金开始，不能直接串联。收益为扣除模拟交易成本后的价格收益。

| 样本外窗口 | 轮动基础 | 轮动双倍 | 同期投票双倍 | 等权持有双倍 | 轮动双倍最大回撤 | 因子篮子 Rank IC |
|---|---:|---:|---:|---:|---:|---:|
| 2015-12-31 至 2016-08-30 | 3.76% | 2.51% | 0.02% | 10.31% | 7.30% | -0.0752 |
| 2016-08-31 至 2017-05-02 | -4.26% | -6.31% | -7.66% | 7.12% | 8.21% | 0.1228 |
| 2017-05-03 至 2017-12-29 | 5.21% | 1.74% | 3.83% | 14.44% | 4.64% | -0.0083 |

同期投票与轮动使用相同的预热和调仓时间。等权持有是引擎的定期恢复等权基准，较早入场，仓位也不同。初始训练 250 日，隔离 1 日，每次留出 168 日。每 5 日调仓，单笔固定 1 美元加 5 基点手续费和 10 基点滑点，双倍场景三项翻倍。完整证据见 [组合报告](report.json)、[配置](manifest.json) 和 [研究计划](study.json)。

[因子检验](factors.json) 独立于组合交易，不参与回测配权。每五个交易日取一次横截面，以前一收盘及更早数据计算 5、10、20 日动量、5 日反转、距高点和下行风险。标签为当日开盘至五日后开盘收益，标签和信号均限于各自窗口。训练期至少 12 个有效截面且平均秩相关为正，按训练 Rank IC 从高到低筛选，与任一已选因子的共同截面不足 12 个或平均绝对秩相关达到 0.75 时排除。等权合成标准化排名，每个留出窗有 29 个观测。未校正多重比较，不能推断显著性。三个窗口共用历史，已经查看过的结果不能用作后续调参的独立验收。

数据取自 [Plotly 历史快照](https://github.com/plotly/datasets/blob/master/all_stocks_5yr.csv)，[文件指纹](source.json) 锁定版本。2015–2017 年人工选取八只存续股票，共 6040 行，59 行开盘或收盘按美分四舍五入。按日期严格对齐，不补缺。未核实当时成分股、复权、分红、开盘可交易性和数据修订记录。存在幸存者偏差，不能代表整个市场、当下行情或实盘成交。仓库不附原始行情。

在仓库根目录安装项目后运行以下命令，输出目录须为新目录。

```bash
curl -fL https://raw.githubusercontent.com/plotly/datasets/master/all_stocks_5yr.csv -o /tmp/evo-stocks.csv
python examples/us_rotation.py /tmp/evo-stocks.csv runs/us-research
python -m evoquant verify-portfolio-study --manifest runs/us-research/manifest.json --study runs/us-research/study.json --report runs/us-research/report.json
diff docs/research/us-rotation-2015-17/factors.json runs/us-research/factors.json
```
