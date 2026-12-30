# A股公开历史样本审计与固定规则回放（非PIT）

历史资料即便公开免费，也不能直接补造证券名单、ST状态或历史可得时点。此独立研究工具接受明确非PIT的有限样本，不进入正式全市场选股/学习门禁，不输出已校准概率或自动晋级。

清单 `schema=evoquant.retrospective-mainboard-input/1`：声明 `dataset_kind`（synthetic 或 retrospective_public_sample）、`source`、`revision`、`declared_license`、`calendar_source`、`calendar`（独立声明22–366交易日）、`symbols`（2–32只主板六位代码）、`bars_file`、`bars_sha256`、`limitations`。同目录 CSV 表头 `session,symbol,open,high,low,close,prev_close,volume,amount,upper_price,lower_price`，真实未复权价格、股数及人民币金额；缺字段不可编造。金额、上下限缺值单独记录。数据来源与历史真实性不会被软件独立认证。

- 审计：按日历与声明股票检查缺行、普通10%价格带/前收连续性；明确未知，缺整行拒绝回放，不填补。
- 固定规则：5日、20日趋势、样本相对强度/量比及现金；20日连续已观察历史，单个下一开盘代理入场，下一交易日开盘代理退出，隔两日不重叠。上限无法买、下限无法卖及断裂分别记为明确无成交或未知未结算。两档成本、按一手及2万元固定槽位，严格计划胜率上下界和全部周期收益不完整则空值。
- 回放不是真实证券交易或历史可得性证明；只是固定规则的有限回顾，对正式模型无自动晋级权。

```bash
python -m evoquant retrospective-mainboard --manifest sample.json --out audit.json
python -m evoquant retrospective-mainboard --manifest sample.json --replay --out report.json
python -m evoquant retrospective-mainboard --manifest sample.json --replay --verify report.json
```
桌面“数据/策略”分别接入对应功能。固定研究协议见 [RETROSPECTIVE_MAINBOARD_PROTOCOL.md](RETROSPECTIVE_MAINBOARD_PROTOCOL.md)。
