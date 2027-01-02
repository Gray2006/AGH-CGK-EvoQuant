# 横截面扫描校验优化候选

每次调用 market_scan._load 独立创建缓存，输入键为 CSV 解析后的原始字符串。校验成功才会缓存。证券代码最多保留 6,500 项，时间戳 480 项，正数 8,192 项。会话收盘时间和研究截止时点按当次清单计算。没有跨请求状态、磁盘文件或额外后台服务。

保留逐行名单、重复记录、开收盘时点、迟到数据、停牌和价格一致性检查。迟到数据不得提前解析价格。上限价的空字符串单独处理，必填字段仍需严格的正数格式。对于几乎不重复的输入，额外查表和内存占用可能抵消收益。该优化不改变报告格式或交易权限。

```bash
python -m pytest -q tests/test_scan_validation_cache.py tests/test_market_scan.py tests/test_market_rank_audit.py tests/test_market_archive.py
```

此候选只含 Python 校验优化。实验性 Rust 列排名在独立测量脚本中运行，没有引入新的默认依赖。

## Optional Rust backend

Install with `python -m pip install . ./native/rank` using stable Rust. Pass `--rust-preview` to `evoquant market-scan` to enable ranking, fitting, prediction and calibration for the current offline scan. Omit the flag for the Python path. The Python host still determines date boundaries, holdout eligibility and risk checks. The five calibration buckets require at least 20 samples across five independent dates each. Unsupported inputs use the reference calculation. Tests can pass `NativeModel(strict=True)` to fail on fallback. No trading permissions are introduced.
