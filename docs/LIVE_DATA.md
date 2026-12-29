# 实时只读行情及数据健康（开发候选）

行情独立于研究、模拟账户和交易执行器。默认不联网，不需要交易所 API Key，不创建订单；系统不会因为收到报价便自动改变模拟账户。仅接受固定白名单接口和本地明确授权的标准化数据。

## 公开联网适配器

当前提供 OKX 现货公开 `GET /api/v5/market/ticker` 的只读快照（[官方接口与缓存说明](https://www.okx.com/docs-v5/en/#rest-api-market-data-get-ticker)）。使用项目固定 HTTPS 端点，拒绝重定向，不访问账户或交易 API；仅限访问权限及数据使用条款允许的本地研究，不重新发布市场数据。

```bash
python -m evoquant live-poll --db runs/quotes.sqlite --instrument BTC-USDT --create
python -m evoquant live-poll --db runs/quotes.sqlite --instrument BTC-USDT --count 10 --interval 5
python -m evoquant live-status --db runs/quotes.sqlite --instrument BTC-USDT
```

联网拉取失败、未取得新鲜快照或被限速跳过时 CLI 仍输出结构化健康 JSON，但退出码为 3（不是成功）；离线查询和正常导入可返回 0。一次性或有界轮询，默认 1 次；手动设置 1..120 次、间隔 2..60 秒。源级共享持久限速门禁，单请求租约 15 秒，失败指数退避，尊重 Retry-After（限速与拒绝访问不得绕过）。请求使用实际往返计时，行情年龄由来源 `ts` 与本机 UTC 时钟计算。相同时间和内容是重复快照，不写新样本；较早缓存或同一时间内容冲突、未来时间、错误标的均不替换最新有效记录。

本地状态在每次读取时重新计算，不把上次成功当成现在仍实时：源时点距本机观测不超过 15 秒且无声明延迟为新鲜快照，超过 15 秒或声明延迟为延迟，超过 120 秒为陈旧；取数异常显示降级旧缓存。上述是可解释的工作台阈值，不是交易所 SLA。时钟异常不标记新鲜。成功传输的 RTT 与数据年龄严格分开。每标的最多 100000 条唯一快照，达到上限停止写入，不默认删除历史。

原生桌面「09 实时行情」支持手动获取、授权报价导入、只读缓存检查及可关闭刷新。自动刷新默认关闭；仅在该页前台可见、在线且无其他计算任务时每 5 秒尝试，离线模式绝不联网。HTTP 403 禁止自动再次尝试。Studio.html 仍为独立示意，不冒充已接真实行情。

## 四市场授权数据契约

A 股、港股、美股、加密现货可经统一本地只读接口导入宿主有使用权限的最新报价。没有权益实时行情授权时不得把延迟或事后数据标作实时；本阶段未绑定股票在线供应商、实时交易所授权或收费服务。

```json
{"provider":"local:my_authorized_feed","market":"US_EQUITY","instrument":"SYNTH","currency":"USD","source_time_ms":1700000000000,"declared_delay_ms":900000,"last":"100","bid":"99.99","ask":"100.01"}
```

上例仅用于解释字段，不是实时真实报价；写入 JSON 后：

```bash
python -m evoquant live-import --db runs/quotes.sqlite --input quote.json --create
python -m evoquant live-status --db runs/quotes.sqlite --provider local:my_authorized_feed --market US_EQUITY --instrument SYNTH
```

字段约束：来源标识、市场、标的、币种、Unix 毫秒源时点、明确延迟毫秒、正价格字符串及有效买卖价差。不能用文件冒充 OKX 在线接口。宿主负责授权、准确时点与声明延迟；本地导入并不证明提供方的真实性或许可。

## 实测与未完成边界

2026-12-29 UTC 11:56，使用真实公开 OKX BTC-USDT 接口连续两次独立 GET，返回两条不同源时间且实际通过数据健康与持久化：
- 第一条来源时点 11:56:37.066 UTC，观测时数据年龄 954 ms，往返 3710 ms。
- 第二条来源时点 11:56:41.859 UTC，观测时数据年龄 839 ms，往返 1661 ms。
- 两条均当时新鲜，通过 SQLite 保存，重新打开可查；模型调用 0、交易通道 0。仅证明该次公共接口可达和时点机制，不承诺持续实时性、数据可靠性或可盈利。
- 测试覆盖重复、冲突、乱序、未来时点、速率/跨连接请求门禁、延迟标签、缓存破坏、四市场统一输入。CI 使用独立合成数据，不对公共站点反复发请求。

下一步：在获取合适授权后接可追溯的股票在线数据适配器，进一步支持 WebSocket/实时分钟线、行情回放与组合研究，保持行情产生、模拟执行和风险审批分离。
