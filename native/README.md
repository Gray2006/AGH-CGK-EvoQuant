# 原生模块开发

`sector` 按交易日批量计算剔除自身后的板块与市场因子，沿用宿主的求和顺序和覆盖率阈值。覆盖不足时跳过该证券。
`calibration::holdout` 按留出日分别选取模型与启发式排名前五名。同分按证券代码、原始顺序比较。日期边界、全量误差和晋级门槛仍由宿主控制。

`calibration` 是纯 Rust 库，负责样本分箱、独立交易日计数、概率平滑和最小样本数。它不导入 Python、界面或模型 SDK。`rank` 依赖该库，负责 Python 接口和错误转换。宿主负责输入来源、调用权限和对外报告。这个拆分不修改存储格式，不自动启用扩展。

## 独立验证

在仓库根目录使用稳定版 Rust 运行以下命令。第一条仅测试核心规则，无需安装 Python 或链接解释器。

```sh
cargo test --locked --manifest-path native/Cargo.toml -p calibration -p sector
cargo fmt --manifest-path native/Cargo.toml --all -- --check
cargo clippy --locked --manifest-path native/Cargo.toml -p calibration -p sector --all-targets -- -D warnings
```

## 集成验证

同一仓库的原生模块共用 `native/Cargo.lock`。在已安装项目依赖的隔离 Python 3.12 环境中运行 `python -m pip install ./native/rank`。双平台工作流位于 `.github/workflows/rust-core.yml`。模块内部版本独立于应用版本。调用方按 API 版本 1 检查兼容性，旧宿主可继续使用 Python 路径。

## 离线组合模拟

在组合模拟、研究及对应复核命令中传入 `--rust-preview`，或使用 `with evoquant.portfolio.rust_portfolio(strict=True) as runtime:`。严格模式在无法调用原生计算时抛出异常。普通模式允许回退。通过 `runtime.matrices`、`runtime.settlements` 和 `runtime.fallbacks` 核对实际执行。

Rust 仅对称计算上三角，乘加沿用宿主的 40 位 Decimal 上下文。整手成交用整数最小货币单位及检查溢出的运算，仍逐笔与独立模拟账本核对，账本不一致时终止。未接入真实交易。去掉开关即可使用原路径复核同一份报告。

## 候选版协方差

安装 rank 扩展后，8 个资产、250 至 2000 期的 Decimal 协方差自动使用 API 1。EVOQUANT_DISABLE_NATIVE=1 关闭自动选择，显式 rust_portfolio() 仍优先。自动选择只影响矩阵运算，模拟结算、信号生成和数据时效限制不变。预览版升级检查使用独立 AppId，保留正式版。
