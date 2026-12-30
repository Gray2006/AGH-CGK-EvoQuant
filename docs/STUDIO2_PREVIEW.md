# Studio 2 单窗口量化研究工作台

此独立视觉方案仅新增 HTML/CSS 前端、Python bridge 和专项测试。保留现有 v0.8.0 桌面源、发行入口和确认的 `docs/studio.html` 原型；不修改原程序或用户已保存的报告。原版可以直接通过原来的命令启动。

Windows 图形工作台使用系统 Edge WebView2 Runtime。Python 核心无需安装图形依赖；可通过 studio 可选依赖启动：

```powershell
python -m pip install -e ".[studio]"
python -m evoquant.studio2 --workspace runs/studio2
```

启动默认空白；人工演示可显式运行真实的离线计算（组合是四个人工 DEMO 标的，通用或声明式四市场是引擎人工样本）。界面展示经独立复验的模拟权益、冻结持仓收盘价格及前后收盘涨跌、风险、真实策略/持有曲线和当前会话任务。不同 scope 单独存储，组合不冒充交易所账户；历史目录必须重新校验才展示。

工作台、行情中心、模拟账户、策略实验室、CGK 进化、审计与评估共六个主入口。“展开全部功能”可直达各工具。工作台持仓旁可展开风险研究，关于和回滚位于设置页。

相关工具宽屏并排，窄屏上下排列。行情与实时数据、模拟账户与历史模拟、CGK 与批量任务、历史复验与 VPS 评估各自同页。策略实验室分为策略与回测、组合与合约、独立验证三组。工坊表达式与趋势基准分别执行，共用行情、市场规则、资金、费用和风险限制。更改输入后需要重新执行两边，才能按新条件比较结果。其他清单和账户独立填写。

覆盖行情与规则、回测、样本外、迁移、策略工厂、组合配置与挖掘、永续合约研究、VPS、CGK 本地研究、批处理、模拟账户、历史纸面模拟、报告复验及导出等 45 个受控操作。可复验既有报告，不自动迁移旧数据库；新可写数据库独立放在工作目录 `studio2-managed` 下。用户显式选择本地输入，桥发放限定操作/字段和文件身份的临时令牌，不接受页面提交的任意文件路径、URL 或命令。Python 入口固定、单工作锁、结果转义、无模型在线调用、无实盘账户、无下单、无上传。

默认离线。固定公开 OKX 只读行情及固定 GitHub 项目更新检测需用户明确开启；行情自动刷新仅当前行情页可见且不忙时执行，有缓存退避，默认关闭；更新自动检查可选启用，每日最多一次，不自动安装或替换程序。测试使用替代行情/更新 fixture，不代表在线网络连通性。

部分低频原版能力尚未完全迁移：完整 HTML 报告及部分高级图表能力仍可使用旧程序。新工作区展示验证结果、实际指标表与可交互的已复验模拟权益曲线（情景选择、滑动查看真实观察点；长序列仅展示端点及分段最大/最小，非插值、不伪造价格），并提供部分导出。旧 SQLite 工作区不会直接变更，CGK 可选依赖需自行安装。设置页的原版回滚入口需显式确认，保留原始桌面程序和设计稿；新工作台不声称与旧版每个细节完全等价。WebView2 bridge 的本地脚本需要 pywebview `evaluate_js` 的 eval 权限，网页网络/对象/提交仍由 CSP 禁用。

实际 Windows 窗口自测（需 Pillow）：

```powershell
python -m pip install "pillow>=12,<13"
python -m evoquant.studio2 --self-test --workspace runs/studio2-native --receipt native.txt --screenshot native.png
```

全尺寸视觉核验（仅页面同源渲染，不冒充原生截图）：

```powershell
python -m evoquant.studio2 --workspace runs/studio2-render --demo PORTFOLIO --export-html actual-render.html
```

静态快照内的数值来自实际人工样本计算，新计算入口禁用。原版 Tk 无需安装 pywebview。v0.9.0 Windows portable 包默认启动 Studio 2，从设置页可打开原版；完整解压后运行 EvoQuant.exe。

数据分类的高级操作「多资产数据质量与来源审查」接受显式本地审计清单，可新建或复验报告。审计完成与研究资格区分：仅在报告明确表示 `eligible_for_generic_portfolio=true` 时满足声明的通用模拟口径，不代表市场来源真实、可执行或盈利。详见 [多资产数据审查](MULTIASSET_DATA_QUALITY.md)。

VPS 复盘的高级操作「账户权益与资金流对账」支持显式本地账户资料清单和既有报告复验；不连接账户。展示费用、资金费、外部转移、已实现与未实现盈亏及不可解释差额。仅声明的单 USDT 线性模型；证据不全时不显示已完成对账，复验不表示外部真实/完整，不是收益率。

Python 安装态与源目录开发态单独验证：独立构建 wheel/sdist 后在两个干净虚拟环境中安装，检查 Studio 2 自带 HTML 及本地实际组合输出、账户人工演示和精确复验。Python 软件包中的原版 `evoquant-desktop` 入口仍不变；新入口 `evoquant-studio` 或 `python -m evoquant.studio2` 需要 studio 可选依赖。Windows 正式包使用同一个冻结 EXE 分别验收 Studio 2 WebView2 和原始 Tk 回滚运行时（不依赖截图库或网络）；亦可使用 `EvoQuant.exe --native-page dashboard`。

策略工坊的「CGK 学习已复验策略族」保留原学习方式；选择「人工数据训练失败诊断」会在独立账本记录已复验人工训练中的固定门限观察（无成交、风险停止、负收益，区分基础与双成本）。仅内置人工数据，不摄入账户、行情、收益数值或留出集，不改变候选/不下单。预算、跨进程续接、零预算只读审计，详见 [诊断契约](FACTOR_GATE_DIAGNOSTICS.md)。该诊断不是对自主学习效果的证明。
