# 外部验证的本地事先承诺与首次结果回执

这一机制用于在外部验证模拟**之前**固定一份已经预检查的完整验证面板。它不是第三方预注册服务，也不能证明操作者此前没见过数据或结果。程序不会执行真实交易。

## 流程

1. 用现有外部验证目录和清单声明训练截止日、全部假设、风控和费用、各研究分块、原始行情及市场规则文件的 SHA-256、独立性声明。先预检查输入、数据身份、规则身份、范围、热启动和资源预算；此阶段不运行策略或计算收益。
2. 在专用本地 SQLite 日志创建第 1 条承诺记录，固定规范化 JSON 清单、每个输入的实际文件摘要和规则摘要、冻结假设、执行配置、固定主检验和多重检验方法。保存返回的 commitment_sha256，最好另存在独立位置。
3. 持同一承诺摘要和原清单进入首次结果阶段。重新校验整个冻结面板；任何参数、候选、截止日、顺序或输入摘要变化均拒绝。使用通过验证的内存快照，不重新开放路径读入未绑定的文件。
4. SQLite 写事务串行化首次计算，将完整原始验证报告、validation_sha256 和 receipt_sha256 原子写入唯一第 2 条记录，并在第 1 条记录上关联首次结果摘要。同样的再次调用只返回首次记录；计算失败回滚，不留下部分结果。
5. 可显式执行独立复算，将所有报告字段与原始首次结果按字节重算比较。验证不改写或补发原结果。

## Python API

- create_commitment(db_path, manifest_path, *, sealed_training=None) -> commitment
- read_commitment(db_path) -> commitment
- read_first_result(db_path, commitment_sha256) -> receipt 或 None
- evaluate_commitment(db_path, manifest_path, commitment_sha256, *, sealed_training=None) -> receipt
- verify_commitment(db_path, manifest_path, commitment_sha256, *, sealed_training=None) -> bool

commitment 的 schema 是 evoquant.external-commitment/1；receipt 的 schema 是 evoquant.external-first-result/1，其 validation 字段是原有 evoquant.external-validation/1 报告，保持旧版报告规范不变。

若承诺针对已有冻结的 CGK 策略，应传入从原训练数据库执行零预算独立审计取得的完整 explore(...) 返回对象，而非仅传 sealed 子字段。程序把训练封存上下文、训练回执摘要和训练范围摘要与外部清单绑定，并检查精确候选、截止日、市场规则类别和风险费用配置；调用者仍负责真正审计训练数据库，承诺模块本身不重新认证这项声明。

## 证据边界

该日志不允许在一个承诺下面换面板重试，亦不允许删除首次结果后静默补算（留存的关联摘要会使不完整日志被拒绝）。但本地 SQLite 与本地时钟并非外部认证的时间戳或不可篡改账本：有完整文件控制权的操作者可替换整个日志，或在别处预先运行同一面板。多个独立创建的日志属于分开的探索活动，不能自动视为独立确认性研究。

程序始终明确报告 external_preregistration_verified=false、independence_verified=false、automatic_deployment=false。现有验证报告在满足显式假设和分块要求时才输出条件符号检验/Holm 结果；局部承诺并不提升统计独立性证据，不代表市场收益或部署许可。

## 命令行入口

```bash
python -m evoquant external-demo --out runs/external-input
python -m evoquant external-commit --manifest runs/external-input/manifest.json --commit-db runs/first.sqlite
python -m evoquant external-first-result --manifest runs/external-input/manifest.json --commit-db runs/first.sqlite --commitment <承诺摘要> --out runs/first-receipt.json
python -m evoquant verify-external-commitment --manifest runs/external-input/manifest.json --commit-db runs/first.sqlite --commitment <同一摘要>
```

要将已审计的 CGK 冻结训练候选绑定到外部承诺，用 `factor-review-register`、`factor-review-first`、`verify-factor-review-commitment`，传入与原有 `factor-review` 完全相同的训练目录、训练 SQLite、CSV/规则、成本/风控及外部清单，另加独立的 `--commit-db`；首次结果及复验需原 `--commitment`。桌面「10 策略工坊」的「预登记外部样本」可选勾选绑定已冻结训练；先冻结，再独立点首次结果。原探索性外部验证入口仍保留，但其结果不能当成新的承诺首次结果。

多个资产由训练挖掘自动配置的组合另见 [冻结组合闭环](PORTFOLIO_COMPOSE.md)。
