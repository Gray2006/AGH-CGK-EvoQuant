# EVO 交易与 OKX VPS 快连

实验功能。桌面「交易」默认打开模拟盘。原有本地模拟账本、OKX 模拟盘和 OKX 实盘互相独立。普通回测、CGK 研究或行情快照不会发单。实盘托管使用真实资金，未经 OKX 联机验收。先在模拟盘完整检查下单、部分成交、暂停、账本重启及紧急处置。

## VPS 首次部署

以下示例面向使用 systemd 的 Linux、Python 3.11+ 和支持 www.okx.com 的账户。仅使用独立子账户和绑定 VPS 出口 IP 的 API Key，禁用提币权限。每个实例只管理一个交易对，首次连接前应空仓、无活动委托，不要手动同时交易。OKX 模拟盘和实盘需分别创建密钥。不要把密钥放到桌面、聊天、命令参数或 Git。

1. 将包含本功能的项目安装在 VPS，例如源码在 /opt/evoquant，执行以下命令。可用已构建的 wheel 安装，避免源码随分支更新。

   ```bash
   cd /opt/evoquant
   python3 -m venv .venv
   .venv/bin/python -m pip install .
   sudo install -d -m 700 /etc/evoquant
   sudo touch /etc/evoquant/demo.env
   sudo chmod 600 /etc/evoquant/demo.env
   sudoedit /etc/evoquant/demo.env
   ```

2. 在上述文件中设置以下四项。用本机密码管理器生成独立随机控制令牌，至少 32 位，仅字母、数字及 `._~-`。示例服务使用交易权限的模拟盘密钥。仅查询可移除服务参数 `--enable-orders`。

   ```ini
   EVO_OKX_DEMO_KEY=<模拟盘 API Key>
   EVO_OKX_DEMO_SECRET=<模拟盘 Secret>
   EVO_OKX_DEMO_PASSPHRASE=<模拟盘 Passphrase>
   EVO_CONTROL_DEMO_TOKEN=<独立控制令牌>
   ```

3. 安装[模拟盘服务](../packaging/vps/evo-okx-demo.service)。模板是 BTC-USDT 现货，单笔名义金额 20 USDT，累计开仓预算 100 USDT。修改配置应使用新账本且先核实旧仓位。

   ```bash
   sudo install -m 644 packaging/vps/evo-okx-demo.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now evo-okx-demo
   sudo systemctl status evo-okx-demo
   ```

4. 服务只监听回环地址。可在电脑端使用 SSH 转发，保持隧道运行期间桌面能控制 VPS。转发断开不停止托管。

   ```bash
   ssh -N -L 18766:127.0.0.1:8766 user@your-vps
   ```

   此时桌面地址填 `http://127.0.0.1:18766`。也可在已有 HTTPS 站点添加[反向代理示例](../packaging/vps/Caddyfile.example)，替换域名并限制来源 IP。桌面只填 HTTPS 源站。不要把控制端口直接放到公网，禁止记录 Authorization 和会话头。旧版 /v1/brief 服务无法控制交易。

5. 电脑使用同版本 Studio 2，进入「交易 → 模拟盘」，填服务地址与控制令牌，选择「一键连接并托管」。控制令牌只保留于当前客户端进程。刷新账户检查最新状态。关闭客户端、断开隧道、切换模式均不会关闭远端托管。服务进程重启后保持暂停。

## 实盘与动态杠杆

实盘使用独立服务、子账户、数据库、控制令牌和端口。用 LIVE 替代上述四个变量名中的 DEMO。启动时使用 `--mode live`，先不加 `--enable-orders`，仅查询核对。实盘启用还需要 VPS 运维明确授予订单权限并在桌面输入「启用实盘自动交易」。控制令牌本身具有服务授予的权限，持有者可直接调用控制 API，桌面确认文字不是第二认证因素。

支持 BTC-USDT、ETH-USDT 及对应的 -SWAP。永续只支持 USDT 线性合约、逐仓、单向净持仓、只做多，卖出仅减仓。单一实例一次只连一个品种。现货不使用杠杆。永续 `--max-leverage` 默认 1，取值 1–3。以下是查询用的永续配置示例。

```bash
python -m evoquant.vps_trading --mode live --instrument BTC-USDT-SWAP --amount 20 --budget 100 --max-leverage 1 --db live-swap.sqlite --port 8767
```

约每轮结束 15 秒后重查。使用 21 根连续已收盘小时线。收盘价高于 5 小时均线且快线高于 20 小时均线，同时 20 个小时收益率的均方根低于 2.5% 才考虑开多。低于 0.4% 时目标 3 倍，低于 1% 时 2 倍，其余 1 倍，再取配置上限。仅空仓开仓前设置并回读。杠杆不放大单笔名义预算。新开仓使用最新卖一限价 IOC，卖出使用买一限价 IOC，成交可能为零或部分成交。开仓意向即预占预算，撤单也不返还。同一根小时线不重复开仓。

**暂停、服务异常、断网或重启均可能使仓位失去软件保护。** 暂停不撤单、不平仓，正在进行的请求可能已成交。买一触及实际开仓均价下方 2% 尝试退出并锁定，不是交易所托管止损，不能保证成交或最大亏损。余额不足、持仓不符、报价过期、杠杆不符或订单异常会停止循环。手动刷新核对，本地 SQLite 记录意向和回执，未知回执先按客户订单号查询，禁止盲目重发。若状态不明、出现零碎余仓或需要紧急处理，请直接在 OKX 核对持仓和订单并处置。策略未纳入资金费、强平和账户级亏损上限，禁止将研究结果当作实盘收益保证。
