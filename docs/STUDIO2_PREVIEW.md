# Studio 2 独立真数据预览（未发布）

此独立视觉方案仅新增 HTML/CSS 前端、Python bridge 和专项测试。保留现有 v0.8.0 桌面源、发行入口和确认的 `docs/studio.html` 原型；不修改原程序或用户已保存的报告。原版可以直接通过原来的命令启动。

Windows 实际预览使用系统 Edge WebView2 Runtime 与可选 pywebview 6 系列，未把新依赖加入正式项目：

```powershell
python -m pip install -e .
python -m pip install "pywebview>=6,<7"
python -m evoquant.studio2 --workspace runs/studio2
```

启动默认空白；人工演示可显式运行真实的离线计算（组合是四个人工 DEMO 标的，通用或声明式四市场是引擎人工样本）。界面展示经独立复验的模拟权益、冻结持仓收盘价格及前后收盘涨跌、风险、真实策略/持有曲线和当前会话任务。不同 scope 单独存储，组合不冒充交易所账户；历史目录必须重新校验才展示。

页面七类导航沿用原图；高级原生工具保留且通过明确入口打开**独立**旧版窗口（默认离线），并非 16 个页面全部迁移为 HTML。仍可继续原版工作。新页面不自动同步、下单、交易、访问真实资金、调用模型、读取在线行情或上传任何工作数据。无外链；桥仅允许状态、已限定的人工演示、当前工作目录中的明确报告复验、固定工具标识等功能，不接受任意文件路径或命令。WebView2 bridge 的本地脚本需要 pywebview `evaluate_js` 的 eval 权限，网络/对象/提交仍由 CSP 禁用，所有数据文本转义。

实际 Windows 窗口自测（需 Pillow）：

```powershell
python -m pip install "pillow>=12,<13"
python -m evoquant.studio2 --self-test --workspace runs/studio2-native --receipt native.txt --screenshot native.png
```

全尺寸视觉核验（仅页面同源渲染，不冒充原生截图）：

```powershell
python -m evoquant.studio2 --workspace runs/studio2-render --demo PORTFOLIO --export-html actual-render.html
```

静态快照内的数值来自实际人工样本计算，新计算入口禁用。正式旧版无需安装 pywebview；新预览尚不打包发行。
