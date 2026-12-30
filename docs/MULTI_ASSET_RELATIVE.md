# 多资产相对强弱研究（实验功能，未通过真实数据门禁）

本研究遵循预先登记的 [协议](MULTI_ASSET_RELATIVE_PROTOCOL.md)。对新增 AAVE、LINK 的固定 USDC 池使用同一 CC BY 4.0 [历史数据快照](https://doi.org/10.5281/zenodo.24342126)；UNI 已用于此前研究，不当作新资产。价格是记录的首笔/末笔成交代理，不代表真实订单可成交性。

- **数据审计**：固定2024/25/26（至10月31日）三个区间；AAVE 251/364/304 日，缺115/1/0日；LINK 366/365/304 日，完整。AAVE 源文件含出版者科学计数法存储的整数，不能证明原链低位精度。两资产组合未通过完整性门禁，不补值，不替换，不计算真实模型得分或收益。
- **策略研究工具**：同一日历分组、六日标签清除、相对强弱、同日市场广度、相对成交金额、五个可选 sklearn 教师，等权与可靠性融合、价格单独和全特征直接训练对照。
- **共享资金代理回放**：固定五天观察周期，下一日首笔成交代理开仓，五天后首笔代理退出。半仓、比例成交成本和固定费用双倍压力，逐日净值/回撤、已平仓胜率、盈亏比和盈利因子。分数为冻结的研究模型输出，非真实交易信号；资金是 USDC、分数和份额为理论代理。
- **桌面复验**：运行同一冻结报告的校准及执行回放，验证实际输入 SHA 和同日数据；不重新训练或自动晋级。

```bash
python -m evoquant multi-asset-relative-audit --manifest local/manifest.json --out coverage.json
# only if complete coverage, optional research dependency sklearn:
python examples/multi_asset_relative_study.py --manifest local/manifest.json --out research.json
python -m evoquant multi-asset-relative-replay --manifest local/manifest.json --report research.json --out replay.json
```

两项入口位于桌面数据/策略工作台。清单需声明来源类型（synthetic 或 declared_real）、固定池身份、来源说明和同目录输入 SHA。每份 CSV 表头为 `date,open,high,low,close,base_volume,quote_volume,swap_count`。不可将人工样例结果说成真实收益。

## 研究记录

- 先验协议 SHA256 `78744d71bb30f5dcc6d85aae06483c0280aace34167634e3f07e7eeb07010d99`。独立数据元数据协议 SHA256 `bbba808863d4ea8c695bb0356c98984af13e4a2c5886804eff7597067223261b`。
- 源数据成员解压 SHA256：AAVE `7cfbccaedbed8837d442c77c2e8bd9ce57c9080cdc82ed42ea727324279775c8`，LINK `67eed85b3ea1755e57eb5b6ccc353a5b4e34683dd7f4a14bacfca788d2efa2c9`；由数据整理者核对出版者清单。
- 实际观测文件清单 SHA256 `37c0bc85ffd2c246b894269bc408786e2b55208c3386eee58bc1e05eaf7b05fe`，实际缺失审计回执 SHA256 `320b9518c43c05150681eb3b3eec11c9514585dd69c09b0e65919c72a5cc8c73`。真实训练入口主动拒绝，未生成研究报告。
- 人工完整双资产机制试跑确有五个 sklearn 教师、678 个训练记录及 340 个 OOF 记录。初次人工回归 Huber 优化未收敛，已改为每训练折独立缩放特征/标签，发现不收敛立即拒绝；未使用任何实际行情收益调整。人工完整重跑及桌面复验验证的是机制，不是市场表现。
