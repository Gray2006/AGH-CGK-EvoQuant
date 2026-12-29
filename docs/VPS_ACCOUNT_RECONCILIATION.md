# VPS 本地权益、资金流与盈亏对账

旧版 VPS 成交归因仍然保留原报告与复验语义：它只能说明成交报送的已实现毛利、费用、名义额和声明来源；不能把它直接当到账户净值还原。本模块增加一个独立、只读的账户导出对账契约，不连接交易账户、没有密钥、网络、模型调用、下单或自动操作。只支持调用者明确声明的单范围、单 USDT 线性合约钱包加未实现盈亏口径，不处理多币种担保、借贷、期权、币本位反向合约或换汇。

## 先试运行人工示例

```bash
python -m evoquant.account_reconcile --demo-out runs/artificial-account
python -m evoquant.account_reconcile --manifest runs/artificial-account/manifest.json --out runs/artificial-account/reconcile.json
python -m evoquant.account_reconcile --manifest runs/artificial-account/manifest.json --verify runs/artificial-account/reconcile.json
```

这会生成完整人工导出及本地 SHA-256。人工账户期初 1000 USDT、期末 1111 USDT；净外部资金流 80、成交已实现毛利 30、签名交易费用 −2、签名资金费 −3、显式其他调整 +1、未实现盈亏变化 +5。钱包变化 106，权益变化 111，两端独立钱包/未实现盈亏及依声明合约计算的仓位盈亏均可对账。该人工算例没有真实收益含义。部分订单没有声明来源，仍保留 unknown；货币对账通过不等于已完成全部策略来源复盘。

API：

- `demo(folder)`：生成全新人工示例目录及 manifest，不覆盖。
- `audit(manifest_path)`：读取并生成确定性报告字典。
- `run(manifest, report, verify=False)`：写新报告，或精确复验现有报告字节。

## 明确的输入口径与证据覆盖

真实的本地导出必须由用户授权并事先确认其使用范围，按下述**规范化**格式整理。不要提交实际账号密码、交易密钥、个人标识或私有原始数据到仓库。工具不直接解释交易所任意导出字段，也不会从网上补齐缺失记录。

```json
{
  "schema": "evoquant.vps-account-reconcile-input/1",
  "account_scope": "用户自行声明的本地账户边界",
  "source_kind": "user_declared",
  "currency": "USDT",
  "amount_unit": "USDT_decimal",
  "timestamp_unit": "UTC_ms",
  "valuation_model": "linear_usdt_wallet_plus_unrealized",
  "start_ms": 1704067200000,
  "end_ms": 1704153600000,
  "inputs": {
    "equity": {
      "path": "equity.json",
      "sha256": "<实际原始字节SHA-256>",
      "source": "用户声明的导出来源和版本",
      "coverage": {"start_ms": 1704067200000, "end_ms": 1704153600000, "completeness": "complete"}
    }
  }
}
```

inputs 支持 equity（必需）、fills、contracts、provenance、cashflows、funding、adjustments、positions、risk_events。每个证据流独立声明文件、摘要、来源、UTC 毫秒范围及 completeness（complete / partial / unknown）。complete 必须覆盖完整审计区间，且事件必须落在该证据流声明的区间内。开、末权益和持仓都是边界时点快照；两者正好等于 start、end，覆盖声明也必须绑定这两个时点。所有流使用相同账户范围，不可混用不同账户或重叠范围。

快照表示已包含其时点以前和等于该时点的事件；因此本期事件采用 **(start,end]**。缺失文件应省略对应流，而非填入假零、极小面值或 null 文档。只有真实明确无记录且完整导出时才应提供完整声明的空数组/空对象。partial 仍计算其已知金额，但永远不是完整证据。

所有金额/报价/合约数量采用**明确的十进制字符串**，最多八位小数，不接受 JSON 浮点数，单位按字段说明，未自动换汇或舍入。线性持仓计算保留精确乘积，不将非零差额视为舍入噪声自动忽略。所有输入路径在 manifest 目录下，不允许绝对路径、越界或符号链接；单文件 ≤32 MiB、总输入 ≤96 MiB、事件每流 ≤100,000、合约规格 ≤512、报告 ≤8 MiB。原数据不修改，报告不可覆盖，完整规范化报告复验应字节相同。

## 流格式

以下均为人工示意，可直接观察上面的人工示例生成完整文件。

- **equity.json**：恰好两条，依次期初、期末。每条 `{"ts_ms": ..., "currency":"USDT", "equity":"1000", "wallet_balance":"990", "unrealized_pnl":"10"}`。不明确钱包或未实现时允许字段为 null，绝不反推补值；此时无法声明完整。
- **fills.json**：每笔 `{"instId":"ART-A-USDT-SWAP","tradeId":"art-1","ordId":"order-a","ts":...,"fillPx":"130","fillSz":"10","fillPnl":"30","fee":"-1.25","feeCcy":"USDT","pnlCcy":"USDT"}`。ordId 可省略。fillPnl 是来源报送**未扣本笔手续费的已实现盈亏**；fee 为签名金额，负数费用、正数返佣；fillSz 为合约张数，不是币数。拒绝重复 (instId, tradeId)。按标的及明确的订单来源分组，未匹配保留 unknown；不由编号前缀或大额成交判断来源。
- **contracts.json**：合约规格如 `{"ART-A-USDT-SWAP":{"type":"linear","settle_ccy":"USDT","ctval_unit":"base","ctVal":"0.1"}}`。ctVal 为每张基础标的单位，须明确适用审计区间。没有规格则该标的名义额/线性持仓计算不可知，明确标记缺失，不使用默认面值。
- **provenance.json**：局部订单来源声明如 `{"order-a":{"module":"trend","source":"用户导出的决策日志"}}`，不是来源真实性认证。无匹配或文件缺失不影响金额本身的已知小计，但无法称所有策略来源完整。
- **cashflows.json**：每条 `{"event_id":"flow-1","ts_ms":...,"currency":"USDT","kind":"external_in","amount":"100"}`；external_in 必须正，external_out 必须负。只记穿过已声明账户范围边界的资金流（包括边界外转账）；账户范围内部划转不增加整个范围权益。不要把成交利润作为转入转出。
- **funding.json**：每条 `{"event_id":"fund-1","ts_ms":...,"currency":"USDT","kind":"funding","instrument":"ART-A-USDT-SWAP","amount":"-3"}`；签名资金费需与成交费/已实现盈亏分开。按声明标的汇总。
- **adjustments.json**：每条 `{"event_id":"adj-1","ts_ms":...,"currency":"USDT","kind":"other_equity_adjustment","amount":"1","reason":"声明的其他权益调整原因"}`。只能由明确、独立的原始调整证据支持，不能把对账差额自动挪入此类别。已列成交费、资金流或资金费不得重复计入。现金流/资金费/调整的 event_id 要求跨三流唯一；仍无法证明不同编号不存在同一经济事项的重复。
- **positions.json**：两条边界快照，`{"ts_ms":...,"currency":"USDT","positions":[{"instrument":"ART-A-USDT-SWAP","side":"long","contracts":"10","entry_price":"100","mark_price":"110","unrealized_pnl":"10"}]}`。每个标的每方向一条，long / short；没有持仓时在真实完整声明的边界快照内使用空数组。以声明的 ctVal × 张数 × (标记价 − 入场价) × 方向计算线性未实现盈亏，比对每条报送值和钱包快照的汇总值。此模块不从成交重构实际仓位成本、逐笔平仓配对或标记价真伪。
- **risk_events.json**：非货币风险记录 `{"event_id":"risk-1","ts_ms":...,"kind":"manual_pause","reason":"明确记录的原因","instrument":"ART-A-USDT-SWAP"}`；kind 可为 stop、liquidation、margin_alert、manual_pause、other，instrument 可省略。只保留数量、类型与首末事件时点，不自动将事件当作资金费或损失。强平实际费用等必须由非重叠的货币流另行提供。

## 对账与状态

使用同一 USDT 账户范围：

```
钱包变化 = 外部资金流 + 已实现成交毛利 + 签名交易费用
          + 签名资金费 + 明确其他权益调整
权益变化 = 钱包变化 + (期末未实现盈亏 - 期初未实现盈亏)
```

同时核对两端权益是否等于钱包加未实现盈亏，以及持仓逐条线性公式、持仓合计与账户快照未实现盈亏。报告显示已知各分项和未知项、实际观察到的首末事件时点、声明覆盖范围、按模块/标的成交归因、剩余持仓和风险事件信息，以及**每一项差额**。不将差额自动调节为零。

- `locally_reconciled`：必要货币流与合约、边界持仓和钱包/未实现字段均完整声明，全部可计算差额及持仓逐条差额为零。仅说明本地声明模型与导出文件算术一致。
- `unexplained_difference`：必要货币证据均完整声明，但一项或多项差额非零，或逐条持仓与线性估值不匹配。差额具体原因未知，不能硬归因。
- `insufficient_evidence`：缺失/部分/未知货币流、未声明的快照字段或未知合约规格。即使已知小计刚好和权益变化一致，也不能提升为完整对账。非零差额此时是相对**已知分项**的差额，而非确定账户错误。

风险事件和模块来源完整性独立标注；缺失风险事件或未知成交模块不能称完整复盘。程序退出成功只代表正常生成/复验报告，不代表对账通过；需查看 status。无论哪种状态，交易所真实来源、历史证据外部完整性、真实账户重建和收益率均明确未认证。扣除外部净资金流后的权益变化是 USDT 金额而非可比较收益率（没有 TWR、IRR 或收益率承诺）。本地原始交易、资金流、持仓及结果保持私有。
