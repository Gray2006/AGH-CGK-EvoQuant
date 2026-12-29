# 多维评估与 VPS 只读接口

在 Studio 2 首页打开「多维评估」，或进入「审计记录 → 多维评估与 VPS」。同一个操作菜单也能切换到现货验证、成交归因和账户对账。选择「人工演示」即可查看虚构公司。点击一个维度筛选时间线，再点一次恢复全部。操作结果显示实际数据来源和 UTC 截止时间，顶部市场切换不会改变快照所属的标的。

![虚构公司与模拟事件](studio2-brief.png)

## 数据提供方

服务只提供一份指定的 UTF-8 JSON 文件。数据由有权使用的来源生成，服务不会抓取新闻或访问交易账户。先用 [示例快照](../examples/vps-brief.json) 测试。服务端和客户端分别通过环境或密钥管理器注入相同的 `EVO_VPS_TOKEN`，使用随机生成的 24 至 256 位 URL 安全字符。不要提交令牌、在 URL 中传递令牌或将令牌写入报告。

```bash
python -m evoquant.vps_feed serve --file examples/vps-brief.json --port 8765
```

默认只监听 127.0.0.1。远程部署时在 VPS 上用 HTTPS 反向代理转发 `GET /v1/brief`，保留 Authorization 请求头，设置连接超时、限流并关闭缓存。不要将内置 HTTP 服务直接暴露到公网。数据更新时，先校验新文件，再原子替换服务读取的文件。

- 请求头为 `Authorization: Bearer <token>`。成功时返回 200、application/json，最多 8 MiB。鉴权失败返回 401，基本快照校验失败返回 422。行情内容会在请求学习或模拟时另行复验。
- 客户端启动前设置 `EVO_VPS_ORIGIN` 为 HTTPS 源站，例如 `https://research.example.org`。本机测试可设为 `http://127.0.0.1:8765`。客户端拒绝重定向。桌面仅在选择「VPS 在线拉取」并执行时发起请求。
- 不部署服务也可选择「本地快照」打开 JSON，或在命令行运行下例。客户端保留原始快照，文件名使用内容 SHA-256。请限制本地缓存访问权限，并按数据许可清理历史文件。摘要用于复验，不能证明来源真实性。

```bash
python -m evoquant.vps_feed run --file examples/vps-brief.json
```

## 评估约定

顶层 `schema` 为 `evoquant.vps-brief/1`。每份快照仅含一个市场、一家公司或一个标的。市场可选 CN_A、US_EQUITY、HK_EQUITY、CRYPTO_SPOT。事件数组最多 500 条。每条提供唯一 id、维度 axis、摘要 title、可追溯来源 source 及三个 UTC 时间。所有时间采用 YYYY-MM-DDTHH:MM:SSZ。须满足 published ≤ available < expires，且仅在 available ≤ as_of < expires 时计入。快照截止时间不能在未来。历史回放按声明的截止时间处理，旧快照不会自动变为今日数据。

| 维度 | 输入和计算 |
| --- | --- |
| company 公司财务 | 使用最新发布的有效财务摘要。ROE 和经营现金流各按正、零、负计 +1、0、−1。资产负债率低于 50% 计 +1，高于 70% 计 −1，其余计 0。三项平均乘以 100。百分比填百分数，现金流使用公司报告原币单位。 |
| news 新闻、policy 政策、geopolitics 地缘政治、industry 行业、macro 宏观 | 每条 impact 为上游人工或模型给出的 −100 至 100 影响判断。每维等权平均，正负并存标记分歧。请在 source 中注明来源及判断版本。 |

仅显示有证据的维度分数。覆盖率按六个维度计算，每维最多显示最近 12 条，评分使用全部有效记录。财务规则属于透明的初筛假设，对银行等行业需另行校准。事件判断不等于事实核验，分数不表示收益率或概率。程序不会根据此评分调整 CGK、策略仓位或订单。

## 接入行情并定时运行

准备已通过 EvoQuant 验证的历史目录、独立交易日历以及匹配 market 和 symbol 的上下文 JSON。历史目录包含 manifest.json、history.csv、market.csv、profile.json。历史截止时间不能晚于评估时间。打包输出路径必须尚不存在。

```bash
python -m evoquant.vps_feed pack --file context.json --folder runs/cache/历史摘要 --calendar calendar.csv --out bundle.json
python -m evoquant.vps_feed run --file bundle.json --root runs/my-desk --sessions 20 --budget 3 --probes 2
```

也可以由上游按约定提供 history 对象。profile 是市场规则对象，csv 和 calendar 是完整 CSV 字符串，revision 是数据来源及修订标识，as_of 是历史截止时间，省略时使用外层截止时间。日历前六列与行情逐行核对。历史模拟沿用现有市场规则和整数金额约束，部分小数交易单位可能无法表示。

定时任务从配置的 VPS 拉取快照。下例每轮完成后等待 300 秒，最多 12 轮。默认只评估一次，三项执行预算均为 0。启用研究须安装项目的 CGK 可选依赖。

```bash
python -m evoquant.vps_feed run --root runs/my-desk --cycles 12 --interval 300 --sessions 20 --budget 3 --probes 2
```

- sessions 每轮最多推进 256 个交易日。账本绑定冻结历史、日历、策略和配置。同一历史可继续对账，单独更新新闻时保留 history.as_of。更换行情快照会独立建账，不自动迁移持仓。
- budget 每轮最多新增 32 条训练回执。默认策略族使用 80 日初始训练、1 日间隔、60 日留出、2 至 8 折，适合 201 至 620 日。每轮重新计算并复验，重复训练证据不重复记账。回执预算不限制复验计算量。
- probes 每轮最多主动选择 16 个训练点，至少 143 日。保留最后 60 日和 1 日隔离带，CGK 从三个预登记策略族的 15 个候选中选择未测参数。训练前缀、市场规则、目录和配置相同才复用进度。触发行情质量检查的训练前缀暂停探索。不会把其他公司的参数直接套入当前公司。
- 在工作目录创建名为 PAUSE 的文件，任务将在下一轮前退出。移除后重新运行同一命令即可续跑。请使用单个写入进程。异常时任务停止，检查结果后重启。学习、探索、模拟各自提交，后续阶段失败不会撤销已提交的回执。桌面缓存位于工作区 studio2-managed/feed-cache。
