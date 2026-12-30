# EvoQuant online research gateway (optional research service)

One shared single-owner research host, optional browser UI for phone and desktop. The existing offline desktop and Android import-only viewer are preserved. This is not a public hosted service, brokerage connection, full market streaming feed, or a full online replacement of the desktop.

## Run locally

```sh
pip install -e ".[online,cgk]"
python -m evoquant online-init --workspace ./evo-online-workspace
python -m evoquant online-serve --workspace ./evo-online-workspace
```

Open `http://127.0.0.1:8765` in a browser on the server computer. Read `owner.token` on that computer in private; enter it in the browser's connection form. Never put the token in a URL, repository, screenshot or chat. The token exists only in current page memory on the client and is not included in downloaded reports. A single owner must protect the dedicated local workspace and its permissions.

For an explicitly authorized private network or existing TLS reverse proxy, keep the listener private, ensure the phone trusts the certificate and reach the host over HTTPS. Direct network listening requires **both** `--tls-cert` and `--tls-key` with `--host 0.0.0.0`; there is no public relay, automatic port forwarding, remote cloud deployment, or paid hosting. The server must be running; a phone/browser closing does not stop jobs, but server/process interruption is explicitly recorded. An interrupted worker is not blindly retried, and the same request ID never creates a second job. A maintained cloud/VPS host is necessary if the user's computer will be shut down.

## Shared features and boundaries

- 19 reviewed desktop action types: data preview, backtest, rolling evaluation, fill export, formula and grid/robust/family strategy research, single-market and cross-market training, CGK receipts, market scan, factor mining, portfolio research and portfolio sample-out study, trade/cash/target-duration learning, and replay. Remaining desktop features are not enabled in the gateway until individually checked; the catalog enumerates them rather than pretending at parity.
- Upload scoped files or a ZIP with an explicit relative entry (never arbitrary server paths). The manifest binds extracted names, lengths and SHA-256; bounded entry count, path/role/symlink/size checks; requests and queue bounded. Relative portfolio/transfer data are resolved by the original engine's containment checks. Files are not automatically discovered on the phone or server.
- One local SQLite job ledger, one isolated worker subprocess, stable request ID and result ID. The worker process prevents the desktop CLI's process-wide stdout capture from interfering with the HTTP server. The server verifies artifact SHA-256 before sending; secure browser independently verifies download bytes. Phone and desktop can inspect the same engine report ID and source date. Polling job summaries does not re-execute computation.
- Explicit single-owner bearer authentication for every API, no cookie auth, no CORS or third-party resources, CSP, no-store responses, no on-page model network requests. Workbook/account uploads remain local on the selected host, so only use an accessible trusted host. This is not hardened for anonymous Internet access or independent multiple users. There is no live order API.
- Shared decision study and CGK training receipts are also available in the original Studio 2 strategy workshop and the online registry. Complete verified training, not held-out labels or live quotes, is ingested. Source dates are carried where a report supplies them; missing date remains unknown.

## Public A-share quote option

Start the server with `--enable-sina` to permit an explicit public single-symbol minute lookup. The default does not connect to a quote source. The UI distinguishes cached/recent, delayed, stale, unavailable, provider error and a timestamp anomaly; it does not call an old observation current. Requests are bounded, globally throttled and backed off on failures/refusals. No exchange-certified tick, bid/ask order book, whole market live universe, or executable price. No automatic trade/factor learning from a quote.

Real smoke check on 2026-12-30: the fixed public provider returned `000001` 12.270 CNY for **11:30 China time**, captured around 11:52. The backend correctly marked it stale, not current. This single real response does not demonstrate continuous provider uptime or full-market coverage.

## Verification

```sh
pip install -e ".[dev,online,online-test,cgk]"
python -m pytest -q tests/test_online.py tests/test_decision_learning.py tests/test_studio2_tools.py
```

Actual HTTP test runs Uvicorn on loopback, submits a research job then closes the initial client, reconnects in a new client, verifies report identity, SHA and engine replay, and checks one job only. Separate phone-size and desktop-size Chromium/Edge integration uses the same server and tests browser reconnect and SHA verification. Source/test receipts do not certify a physical phone, APK upgrade, public TLS deployment, broker, whole-market live data, or strategy profitability.

已缓存 A 股分钟观察可使用单次只读请求 `GET /api/v1/quote-watchlist?symbols=600000,000001`，仍须持有 owner token。最多 200 个不重复六位代码，单一 SQL 快照、统一捕获时点、保持请求顺序；缺失、过期、来源错误显式保留，不轮询、不额外请求行情提供方。不等同于全市场实时连接、逐笔报价或可成交价格，也不影响现有 /quote 单证券显式更新与退避。

本地人工分钟缓存可运行 `PYTHONPATH=src python examples/minute_watchlist_benchmark.py` 对比逐证券打开数据库与单查询的中位耗时，并逐项确认状态一致。结果为本地服务层读取，不包含HTTP、供应商或交易延迟。
