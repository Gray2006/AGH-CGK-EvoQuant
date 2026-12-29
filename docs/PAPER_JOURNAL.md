# 本地持久模拟账户

这是独立的研究与纸面交易账本，不是券商账户，不发送真实委托；输入价格和事件由宿主或用户明确提供。所有金额使用整数最小货币单位，通用模式数量使用整数手/份；A 股示例按 100 股整数块和分计价。

## 从零开始

```bash
python -m evoquant paper-init --db runs/paper.sqlite --currency CNY --cash 1000000
```

新建时拒绝现有路径，不覆盖任何文件。通用模式支持单币种、多标的共享现金和显式延迟结算，A 股模式 `--kind a_share --currency CNY` 额外要求每会话提供价格边界和交易许可，日内买入不可卖出，未成交委托在跨会话时失效。它不声称覆盖所有真实 A 股规则。

将下面三行保存为 `events.jsonl`（人工示例，不是真实行情）：

```jsonl
{"id":"s1","action":"submit","order_id":"order-a","order":{"symbol":"SYNTH","side":"buy","lots":2,"limit":400,"fee":10}}
{"id":"f1","action":"fill","order_id":"order-a","price":390,"cash_delay":0}
{"id":"d1","action":"advance"}
```

```bash
python -m evoquant paper-apply --db runs/paper.sqlite --events events.jsonl
python -m evoquant paper-status --db runs/paper.sqlite
python -m evoquant paper-apply --db runs/paper.sqlite --events events.jsonl
```

重复导入同一个事件 ID 与完全相同的 JSON 内容会得到相同历史回执（`replayed: true`），不重复扣款或推进会话。事件 ID 相同但内容改变则拒绝；整个批次中任一条不合法，所有新增操作回滚。可关闭进程重新打开，状态通过从头重放验证。单个账户不同进程的写入受 SQLite 原子事务约束。历史事件不覆盖、不删除。退款或纠错需通过新、受支持的模拟事件表达；本阶段未增加冲销或编辑历史功能。

## 事件协议（v1）

- `submit`：`id`, `action`, `order_id`, `order`，订单字段固定为 `symbol`, `side`, `lots`, `limit`, `fee`。
- `fill`：`id`, `action`, `order_id`, `price`, `cash_delay`。当前只支持全额成交；买入延迟必须为零，卖出可显式设置资金结算会话数。
- `cancel`：`id`, `action`, `order_id`。
- `advance`：`id`, `action`。
- 仅 A 股模型，`set_session`：`id`, `action`, `rules`，如 `{"A":{"lower":900,"upper":1100,"buy":true,"sell":true}}`。

原生桌面「07 模拟账户」提供新建、选择既有 SQLite、选择并导入 JSONL、回放核验、资金/持仓/委托展示；所有操作使用与 CLI 相同的入口。Studio.html 仍为独立界面原型，不连接此数据库。

## 验证边界

输入事务和每一步状态都绑定 SHA-256 链，头部包含事件计数及摘要，能检测篡改、删失、乱序和状态变化；不是外部签名或恶意数据库重写的防护，独立保留头摘要有助于发现整体替换。每次读写从头重放，限定批次 1024 条、4 MiB，单账户最多 20000 条事件，适用于小型本地研究；不是高频事件存储。价格和成交仍由宿主提供，没有真实成交撮合、部分成交、汇率或多币种结算，也不评估盈利能力。不会自动接入 CGK、模型、账户或任何外部交易 API。
