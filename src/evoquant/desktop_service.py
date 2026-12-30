"""Desktop operations: explicit local inputs, verified outputs, no trading channel."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from uuid import uuid4

from .cli import main as cli
from .data import load, synthetic
from .engine import Config, Strategy
from .market import load_market, load_profile
from .report import encoded, replay


def invoke(*args: object, accepted_statuses: tuple[int, ...] = (0,)) -> dict:
    """Use exactly the existing CLI's validation and persistence paths."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        status = cli([str(arg) for arg in args])
    if status not in accepted_statuses:
        raise ValueError(stderr.getvalue().strip() or f"operation failed ({status})")
    return json.loads(stdout.getvalue())


def read_json(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("报告文件缺失或大于 128 MiB")
    obj = json.loads(path.read_bytes())
    if not isinstance(obj, dict):
        raise TypeError("报告必须是 JSON 对象")
    return obj


def preview(csv: Path | None, profile: Path | None = None) -> dict:
    if profile:
        if not csv:
            raise ValueError("市场规则必须配套行情 CSV")
        market = load_market(csv, load_profile(profile))
        snapshot = market.snapshot
        market_name = f"{market.profile.market} / {market.profile.instrument} / {market.profile.currency}"
    else:
        snapshot = load(csv) if csv else synthetic()
        market_name = "用户提供 · 通用规则" if csv else "人工演示行情"
    return {
        "market": market_name,
        "sha256": snapshot.sha256,
        "count": len(snapshot.bars),
        "first": str(snapshot.bars[0].day),
        "last": str(snapshot.bars[-1].day),
        "rows": [
            (str(x.day), str(x.open), str(x.close), x.volume, "是" if x.tradable else "否")
            for x in snapshot.bars[-200:]
        ],
    }


def new_run(workspace: Path, kind: str) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace / f"{kind}-{uuid4().hex}"


def backtest(workspace: Path, csv: Path | None, profile: Path | None, config: Config, lookback: int) -> dict:
    if profile and not csv:
        raise ValueError("市场规则必须配套行情 CSV")
    config.values()
    Strategy("trend", lookback).validate()
    out = new_run(workspace, "backtest")
    if profile:
        data = load_market(csv, load_profile(profile))
        out.mkdir()
        # Freeze the exact bytes; the subsequent CLI uses the immutable local copies.
        (out / "market.csv").write_bytes(data.snapshot.raw)
        (out / "profile.json").write_bytes(encoded(data.profile.__dict__))
        args = [
            "market-backtest",
            "--csv",
            out / "market.csv",
            "--profile",
            out / "profile.json",
            "--out",
            out / "report.json",
            "--lookback",
            lookback,
        ]
        for name in ("initial_cash", "slippage_bps", "max_allocation", "max_drawdown", "max_volume_fraction"):
            args.extend(["--" + name.replace("_", "-"), getattr(config, name)])
        invoke(*args)
        invoke("verify-market", out / "report.json", "--csv", out / "market.csv", "--profile", out / "profile.json")
        raw_report = read_json(out / "report.json")
        result = {"trend": raw_report["result"]}
    else:
        args = ["backtest", "--csv", csv] if csv else ["demo", "--offline"]
        args += ["--out", out, "--lookback", lookback]
        for name in Config.__dataclass_fields__:
            args.extend(["--" + name.replace("_", "-"), getattr(config, name)])
        invoke(*args)
        replay(out / "manifest.json")
        result = read_json(out / "results.json")
    return {
        "path": out,
        "results": result,
        "identity": ({k: raw_report["profile"][k] for k in ("market", "instrument", "currency")} if profile else {}),
        "source": (
            "人工规则及行情"
            if profile and data.profile.source_kind == "synthetic"
            else "用户提供"
            if csv
            else "人工演示"
        ),
        "verified": True,
    }


def reopen(run: Path) -> dict:
    if run.is_symlink() or not run.is_dir():
        raise ValueError("请选择本地回测目录")
    if (run / "manifest.json").is_file():
        replay(run / "manifest.json")
        return {
            "path": run,
            "results": read_json(run / "results.json"),
            "identity": {},
            "source": "人工演示" if read_json(run / "manifest.json")["source"] == "synthetic" else "用户提供",
            "verified": True,
        }
    invoke("verify-market", run / "report.json", "--csv", run / "market.csv", "--profile", run / "profile.json")
    report = read_json(run / "report.json")
    return {
        "path": run,
        "results": {"trend": report["result"]},
        "identity": {k: report["profile"][k] for k in ("market", "instrument", "currency")},
        "source": "人工规则及行情" if report["profile"]["source_kind"] == "synthetic" else "声明式市场",
        "verified": True,
    }


def rolling(workspace: Path, csv: Path | None, profile: Path | None, train: int, test: int, gap: int) -> dict:
    if profile and not csv:
        raise ValueError("市场规则必须配套行情 CSV")
    out = new_run(workspace, "rolling")
    out.mkdir()
    report = out / "report.json"
    if profile:
        data = load_market(csv, load_profile(profile))
        (out / "market.csv").write_bytes(data.snapshot.raw)
        (out / "profile.json").write_bytes(encoded(data.profile.__dict__))
        inputs = ["--csv", out / "market.csv", "--profile", out / "profile.json"]
        action, verify = "market-walkforward", "verify-market-walkforward"
    else:
        inputs = []
        if csv:
            (out / "market.csv").write_bytes(load(csv).raw)
            inputs = ["--csv", out / "market.csv"]
        action, verify = "walkforward", "verify-walkforward"
    invoke(action, *inputs, "--out", report, "--min-train", train, "--test-size", test, "--gap", gap)
    invoke(verify, report, *inputs)
    return {"path": out, "report": read_json(report), "verified": True}


def transfer(workspace: Path, manifest: Path | None) -> dict:
    out = new_run(workspace, "transfer")
    if manifest:
        out.mkdir()
        from .transfer import load_study

        datasets, options = load_study(manifest)
        spec = {"schema": "evoquant.transfer-input/1", **options, "markets": {}}
        for name, data in datasets.items():
            dest = out / name
            dest.mkdir()
            (dest / "market.csv").write_bytes(data.snapshot.raw)
            (dest / "profile.json").write_bytes(encoded(data.profile.__dict__))
            spec["markets"][name] = {"csv": f"{name}/market.csv", "profile": f"{name}/profile.json"}
        source = out / "study.json"
        source.write_bytes(encoded(spec))
        invoke("transfer-study", "--manifest", source, "--out", out / "report.json")
    else:
        invoke("transfer-demo", "--out", out)
        source = out / "study.json"
    invoke("verify-transfer", out / "report.json", "--manifest", source)
    return {"path": out, "report": read_json(out / "report.json"), "manifest": source, "verified": True}


def learn(workspace: Path, csv: Path | None, budget: int) -> dict:
    snapshot = load(csv) if csv else synthetic()
    workspace.mkdir(parents=True, exist_ok=True)
    db = workspace / f"research-{snapshot.sha256}.sqlite"
    from .research import research

    return {"path": db, "report": research(snapshot, db, budget=budget)}


def learn_transfer(workspace: Path, manifest: Path, report: Path) -> dict:
    workspace.mkdir(parents=True, exist_ok=True)
    # A single journal deduplicates peer-training identities even if held-out prices change.
    db = workspace / "transfer-training.sqlite"
    return {"path": db, "report": invoke("transfer-learn", "--manifest", manifest, "--report", report, "--db", db)}


def reopen_rolling(run: Path) -> dict:
    if run.is_symlink() or not run.is_dir():
        raise ValueError("请选择本地研究目录")
    profile, csv, report = run / "profile.json", run / "market.csv", run / "report.json"
    if profile.is_file():
        invoke("verify-market-walkforward", report, "--profile", profile, "--csv", csv)
    else:
        invoke("verify-walkforward", report, *(["--csv", csv] if csv.is_file() else []))
    return {"path": run, "report": read_json(report), "verified": True}


def reopen_transfer(run: Path) -> dict:
    if run.is_symlink() or not run.is_dir():
        raise ValueError("请选择本地研究目录")
    report, manifest = run / "report.json", run / "study.json"
    invoke("verify-transfer", report, "--manifest", manifest)
    return {"path": run, "report": read_json(report), "manifest": manifest, "verified": True}


def export_fills(run: Path, destination: Path) -> int:
    """Export a fresh, independently verified simulation fill ledger, never an order."""
    import csv

    result = reopen(run)
    rows = result["results"]["trend"]["fills"]
    # Fixed trusted keys only; dates, enums and numeric values are reconstructed from the engine.
    fields = ("date", "signal_date", "side", "quantity", "price", "gross", "fee", "slippage_cost", "cash_after")
    with destination.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    **{name: row[name] for name in fields if name != "quantity"},
                    "quantity": row.get("asset_quantity", row.get("shares")),
                }
            )
    return len(rows)


def strategy_experiment(
    workspace: Path,
    csv: Path | None,
    profile: Path | None,
    expression: str,
    parameters_json: str,
    config: Config,
    *,
    study: bool = False,
    robust: bool = False,
    family_catalog_json: str | None = None,
    train: int = 100,
    test: int = 60,
    gap: int = 1,
) -> dict:
    """Freeze local source and exact spec, then compute through CLI and independently replay."""
    from .factor_family import catalog_candidates
    from .strategy_dsl import MAX_EXPRESSION, SCHEMA, ExpressionStrategy
    from .strategy_research import GRID_SCHEMA, candidates, read_object

    family = family_catalog_json is not None
    if family and (not study or not robust):
        raise ValueError("多因子策略族需要稳健性研究模式")
    if robust and not study:
        raise ValueError("稳健性研究需要参数网格")
    if profile and not csv:
        raise ValueError("市场规则必须配套行情 CSV")
    if len(expression) > MAX_EXPRESSION or len(parameters_json) > 4096 or (family and len(family_catalog_json) > 16384):
        raise ValueError("表达式或参数超过长度限制")

    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("重复参数名称")
            obj[k] = v
        return obj

    try:
        params = json.loads(family_catalog_json if family else parameters_json, object_pairs_hook=unique)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("参数必须是合法 JSON 对象") from exc
    spec = {"schema": GRID_SCHEMA if study else SCHEMA, "expression": expression, "parameters": params}
    if family:
        spec, _ = catalog_candidates(params)
    elif study:
        spec, _ = candidates(spec)
    else:
        spec = ExpressionStrategy.from_spec(spec).spec()
    config.values()
    data = load_market(csv, load_profile(profile)) if profile else load(csv) if csv else None
    out = new_run(workspace, "strategy")
    out.mkdir()
    with (out / "spec.json").open("xb") as f:
        f.write(encoded(spec))
    args = []
    if profile:
        (out / "market.csv").write_bytes(data.snapshot.raw)
        (out / "profile.json").write_bytes(encoded(data.profile.__dict__))
        args += ["--csv", out / "market.csv", "--profile", out / "profile.json"]
    elif csv:
        (out / "market.csv").write_bytes(data.raw)
        args += ["--csv", out / "market.csv"]
    action = "strategy-family" if family else "strategy-study" if study else "strategy-backtest"
    options = [
        action,
        "--catalog" if family else "--grid" if study else "--spec",
        out / "spec.json",
        "--out",
        out / "report.json",
        *args,
    ]
    for field in Config.__dataclass_fields__:
        if profile and field in {"fee_fixed", "fee_bps"}:
            continue
        options.extend(["--" + field.replace("_", "-"), getattr(config, field)])
    if study:
        options.extend(["--min-train", train, "--test-size", test, "--gap", gap])
        if robust and not family:
            options.append("--robust")
    invoke(*options)
    invoke("verify-strategy", out / "report.json", *args)
    result = read_object(out / "report.json", 64 * 1024 * 1024)
    return {"path": out, "report": result, "verified": True}


def reopen_strategy(path: Path) -> dict:
    from .factor_family import FAMILY_SCHEMA
    from .strategy_research import REPORT_LIMIT, ROBUST_SCHEMA, RUN_SCHEMA, STUDY_SCHEMA, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择本地策略研究目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    source = report.get("source")
    if source == "market_profile":
        inputs = ["--csv", path / "market.csv", "--profile", path / "profile.json"]
    elif source == "user_csv":
        inputs = ["--csv", path / "market.csv"]
    elif source == "synthetic":
        inputs = []
    else:
        raise ValueError("未知策略数据来源")
    spec = read_object(path / "spec.json")
    expected = (
        report["strategy"]["spec"]
        if report["schema"] == RUN_SCHEMA
        else report["catalog"]
        if report["schema"] == FAMILY_SCHEMA
        else report["grid"]
        if report["schema"] in {STUDY_SCHEMA, ROBUST_SCHEMA}
        else None
    )
    if spec != expected:
        raise ValueError("策略原始配置与报告不一致")
    invoke("verify-strategy", path / "report.json", *inputs)
    return {"path": path, "report": report, "verified": True}


def learn_family(workspace: Path, path: Path, budget: int = 32) -> dict:
    from .factor_family import FAMILY_SCHEMA

    verified = reopen_strategy(path)
    report = verified["report"]
    if report["schema"] != FAMILY_SCHEMA:
        raise ValueError("请选择已复验的多因子策略族报告")
    args = []
    if report["source"] in {"market_profile", "user_csv"}:
        args += ["--csv", path / "market.csv"]
    if report["source"] == "market_profile":
        args += ["--profile", path / "profile.json"]
    workspace.mkdir(parents=True, exist_ok=True)
    db = workspace / "factor-training.sqlite"
    receipt = invoke("factor-learn", path / "report.json", "--db", db, "--budget", budget, *args)
    return {"path": db, "report": receipt, "verified": True}


def _decision_inputs(path, source):
    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择本地冻结决策研究目录")
    if source == "synthetic":
        return synthetic(), None
    csv = path / "market.csv"
    if csv.is_symlink() or not csv.is_file():
        raise ValueError("冻结行情输入无效")
    if source == "user_csv":
        return load(csv), None
    if source == "market_profile":
        market = load_market(csv, load_profile(path / "profile.json"))
        return market.snapshot, market
    raise ValueError("未知决策研究数据来源")


def decision_experiment(workspace, csv, profile, config, *, train=80, test=40, gap=1):
    from dataclasses import replace

    from .decision_learning import decision_study
    from .strategy_research import write_report

    if profile and not csv:
        raise ValueError("市场规则必须配套行情 CSV")
    market = load_market(csv, load_profile(profile)) if profile else None
    snapshot = market.snapshot if market else load(csv) if csv else synthetic()
    source = "market_profile" if market else "user_csv" if csv else "synthetic"
    if market:
        config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
    report = decision_study(
        snapshot, config=config, source=source, market=market, min_train=train, test_size=test, gap=gap
    )
    out = new_run(workspace, "decision")
    out.mkdir()
    if csv:
        (out / "market.csv").write_bytes(snapshot.raw)
    if market:
        (out / "profile.json").write_bytes(encoded(market.profile.__dict__))
    write_report(out / "report.json", report)
    return reopen_decision(out)


def strategy_evolution(workspace, csv, profile, config, *, train=80, test=40, gap=1, cycles=3):
    from dataclasses import replace

    from .strategy_evolution import evolve
    from .strategy_research import write_report

    if profile and not csv:
        raise ValueError("市场规则必须配套行情 CSV")
    market = load_market(csv, load_profile(profile)) if profile else None
    snapshot = market.snapshot if market else load(csv) if csv else synthetic()
    source = "market_profile" if market else "user_csv" if csv else "synthetic"
    if market:
        config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
    report = evolve(snapshot, config, source=source, market=market, train=train, test=test, gap=gap, cycles=cycles)
    out = new_run(workspace, "evolution")
    out.mkdir()
    if csv:
        (out / "market.csv").write_bytes(snapshot.raw)
    if market:
        (out / "profile.json").write_bytes(encoded(market.profile.__dict__))
    write_report(out / "report.json", report)
    return reopen_evolution(out)


def reopen_evolution(path):
    from .strategy_evolution import verify
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择本地冻结策略迭代研究目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    snapshot, market = _decision_inputs(path, report.get("source"))
    if not verify(snapshot, report, market=market):
        raise ValueError("策略迭代报告或冻结输入复验不一致")
    return {
        "path": path,
        "report": report,
        "verified": True,
        "source": "人工样本" if report["source"] == "synthetic" else "用户提供历史行情",
    }


def reopen_decision(path):
    from .decision_learning import verify_study
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择本地冻结决策研究目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    snapshot, market = _decision_inputs(path, report.get("source"))
    if not verify_study(snapshot, report, market=market):
        raise ValueError("决策研究报告或冻结输入复验不一致")
    return {
        "path": path,
        "report": report,
        "verified": True,
        "source": "人工样本" if report["source"] == "synthetic" else "用户提供历史行情",
    }


def learn_decision(workspace, path, budget):
    from .decision_learning import learn_training

    verified = reopen_decision(path)
    report = verified["report"]
    snapshot, market = _decision_inputs(path, report["source"])
    db = workspace / "decision-training.sqlite"
    receipt = learn_training(snapshot, report, db, market=market, budget=budget)
    return {
        "path": db,
        "study_report_id": path.name,
        "report": receipt,
        "verified": True,
        "new_training_receipts": receipt["new_receipts"],
        "complete": receipt["complete"],
        "holdout_ingested": False,
    }


def _freeze_external(workspace: Path, manifest_path: Path, *, kind: str = "external") -> Path:
    from .independent_validation import MANIFEST_SCHEMA, MAX_INPUT_BYTES, MAX_UNITS, _contained, _identifier
    from .strategy_research import read_object

    manifest = read_object(manifest_path)
    episodes = manifest.get("episodes")
    if manifest.get("schema") != MANIFEST_SCHEMA or type(episodes) is not list or not 2 <= len(episodes) <= MAX_UNITS:
        raise ValueError("外部验证目录必须声明 2..64 个本地样本")
    out = new_run(workspace, kind)
    out.mkdir()
    (out / "episodes").mkdir()
    (out / "original-manifest.json").write_bytes(encoded(manifest))
    root = manifest_path.resolve().parent
    names = set()
    input_bytes = 0
    for entry in episodes:
        if type(entry) is not dict:
            raise ValueError("外部验证样本格式无效")
        name = _identifier(entry["id"])
        if name in names:
            raise ValueError("样本名称重复")
        names.add(name)
        for field, checksum, extension, limit in (
            ("csv", "sha256", ".csv", 32 * 1024 * 1024),
            ("profile", "profile_sha256", "-profile.json", 64 * 1024),
        ):
            if field not in entry:
                continue
            original = _contained(root, entry[field], entry[checksum], limit)
            input_bytes += original.stat().st_size
            if input_bytes > MAX_INPUT_BYTES:
                raise ValueError("外部样本合计超过大小限制")
            local = "episodes/" + name + extension
            with original.open("rb") as source, (out / local).open("xb") as target:
                target.write(source.read(limit + 1))
            entry[field] = local
    (out / "manifest.json").write_bytes(encoded(manifest))
    return out


def external_experiment(workspace: Path, manifest_path: Path) -> dict:
    out = _freeze_external(workspace, manifest_path)
    invoke("external-validate", "--manifest", out / "manifest.json", "--out", out / "report.json")
    return reopen_external(out)


def reopen_external(path: Path) -> dict:
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择外部验证运行目录")
    invoke("verify-external", path / "report.json", "--manifest", path / "manifest.json")
    return {"path": path, "report": read_object(path / "report.json", REPORT_LIMIT), "verified": True}


def external_evidence_experiment(workspace: Path, manifest_path: Path, *, evaluate: bool = False) -> dict:
    from .external_evidence_audit import audit_report, audited_validation_report
    from .strategy_research import write_report

    out = _freeze_external(workspace, manifest_path, kind="external-audit")
    report = audited_validation_report(out / "manifest.json") if evaluate else audit_report(out / "manifest.json")
    write_report(out / "report.json", report)
    return reopen_external_evidence(out)


def reopen_external_evidence(path: Path) -> dict:
    from .external_evidence_audit import VALIDATION_SCHEMA, verify
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择独立外部证据审计运行目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    if not verify(path / "manifest.json", report):
        raise ValueError("外部证据审计复算不一致")
    audit = report["audit"] if report["schema"] == VALIDATION_SCHEMA else report
    return {
        "path": path,
        "verified": True,
        "审计范围": "检查精确比例路径重用；未证明样本独立性或市场收益",
        "复用样本对数": len(audit["reused_path_pairs"]),
        "允许条件统计推断": audit["conditional_inference_allowed"],
        "结果状态": audit["status"],
        "report": report,
    }


def explore_family(
    workspace: Path,
    csv: Path | None,
    profile: Path | None,
    catalog_json: str,
    config: Config,
    *,
    budget: int = 4,
    seal: bool = False,
) -> dict:
    from dataclasses import replace

    from .cgk_compat import SUPPORTED_VERSIONS
    from .factor_exploration import explore, prepare
    from .report import digest
    from .strategy_research import read_object

    if profile and not csv:
        raise ValueError("市场规则必须配套训练行情 CSV")
    if len(catalog_json) > 16384:
        raise ValueError("训练目录超过大小限制")

    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("重复训练目录字段")
            obj[k] = v
        return obj

    try:
        catalog = json.loads(catalog_json, object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError("无效训练目录 JSON") from exc
    market = load_market(csv, load_profile(profile)) if profile else None
    snapshot = market.snapshot if market else load(csv) if csv else synthetic()
    source = "market_profile" if market else "user_csv" if csv else "synthetic"
    if market:
        config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
    manifest, _, _ = prepare(snapshot, catalog, config, source, market)
    # A supported runtime upgrade must reopen the previous exact workspace, not
    # silently start a second experiment over the same already-seen training data.
    alternatives = [
        (workspace / ("explore-" + digest(encoded(m))), m)
        for v in SUPPORTED_VERSIONS
        for m in [{**manifest, "cgk_version": v}]
    ]
    existing = [(p, m) for p, m in alternatives if p.exists() or p.is_symlink()]
    if len(existing) > 1:
        raise ValueError("同一训练输入存在多个版本工作区；请明确复验原记录")
    if existing:
        path, manifest = existing[0]
    else:
        path = workspace / ("explore-" + digest(encoded(manifest)))
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("训练工作区不能是符号链接")

    def freeze(name, raw):
        target = path / name
        if target.is_symlink():
            raise ValueError("训练文件不能是符号链接")
        if target.exists():
            if target.read_bytes() != raw:
                raise ValueError("已冻结训练输入与当前不一致")
        else:
            with target.open("xb") as file:
                file.write(raw)

    freeze("manifest.json", encoded(manifest))
    freeze("catalog.json", encoded(manifest["catalog"]))
    if csv:
        freeze("training.csv", snapshot.raw)
    if market:
        freeze("profile.json", encoded(market.profile.__dict__))
    # Reopen the frozen inputs to ensure the actual entry point never consults future data.
    catalog = read_object(path / "catalog.json")
    market = load_market(path / "training.csv", load_profile(path / "profile.json")) if market else None
    snapshot = market.snapshot if market else load(path / "training.csv") if csv else synthetic()
    result = explore(
        snapshot, catalog, path / "training.sqlite", config, source=source, market=market, budget=budget, seal=seal
    )
    if result["sealed"]:
        freeze("sealed-hypothesis.json", encoded(result["sealed"]))
    return {"path": path, "report": result, "verified": result["independent_audit_backtests"] > 0}


def reopen_exploration(path: Path) -> dict:
    from .factor_exploration import explore
    from .strategy_research import read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择冻结的训练工作区")
    if any((path / name).is_symlink() for name in ("training.csv", "profile.json")):
        raise ValueError("训练输入不能是符号链接")
    m = read_object(path / "manifest.json")
    cat = read_object(path / "catalog.json")
    source = m["source"]
    market = (
        load_market(path / "training.csv", load_profile(path / "profile.json")) if source == "market_profile" else None
    )
    snapshot = market.snapshot if market else load(path / "training.csv") if source == "user_csv" else synthetic()
    report = explore(
        snapshot,
        cat,
        path / "training.sqlite",
        Config(**m["config"]),
        source=source,
        market=market,
        budget=0,
        audit=True,
    )
    if report["manifest"] != m:
        raise ValueError("训练工作区清单与回执不一致")
    if report["sealed"] is not None and read_object(path / "sealed-hypothesis.json") != report["sealed"]:
        raise ValueError("封存候选文件与回执不一致")
    return {"path": path, "report": report, "verified": True}


def _sealed_review_report(training: Path, manifest_path: Path) -> dict:
    from .factor_exploration import review
    from .strategy_research import read_object

    if (
        training.is_symlink()
        or not training.is_dir()
        or any((training / name).is_symlink() for name in ("training.csv", "profile.json"))
    ):
        raise ValueError("训练目录或输入不能是符号链接")
    m = read_object(training / "manifest.json")
    source = m["source"]
    market = (
        load_market(training / "training.csv", load_profile(training / "profile.json"))
        if source == "market_profile"
        else None
    )
    snapshot = market.snapshot if market else load(training / "training.csv") if source == "user_csv" else synthetic()
    result = review(
        snapshot,
        read_object(training / "catalog.json"),
        training / "training.sqlite",
        manifest_path,
        Config(**m["config"]),
        source=source,
        market=market,
    )
    if result["sealed_training"] != read_object(training / "sealed-hypothesis.json"):
        raise ValueError("训练封存文件与独立复验不一致")
    return result


def exploration_review(workspace: Path, training: Path, external_manifest: Path) -> dict:
    from .strategy_research import read_object, write_report

    if training.parent.resolve() != workspace.resolve() or training.is_symlink():
        raise ValueError("请选择同一工作区内的冻结训练记录")
    sealed = read_object(training / "sealed-hypothesis.json")
    if not sealed or not sealed["review_hypothesis"]:
        raise ValueError("没有可复验的冻结候选")
    # Reject mismatched hypothesis/cutoff before copying the external file set.
    m = read_object(external_manifest)
    if m.get("hypotheses") != [sealed["review_hypothesis"]] or m.get("training_cutoff") != sealed["training_cutoff"]:
        raise ValueError("外部目录必须与冻结候选和训练截止日一致")
    out = _freeze_external(workspace, external_manifest, kind="sealed-review")
    (out / "training-ref.json").write_bytes(
        encoded({"directory": training.name, "training_receipt_sha256": sealed["training_receipt_sha256"]})
    )
    write_report(out / "report.json", _sealed_review_report(training, out / "manifest.json"))
    return reopen_exploration_review(out)


def reopen_exploration_review(path: Path) -> dict:
    import re

    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择封存候选的外部复验目录")
    ref = read_object(path / "training-ref.json")
    name = ref.get("directory")
    if type(name) is not str or not re.fullmatch(r"explore-[a-f0-9]{64}", name):
        raise ValueError("无效训练工作区路径")
    report = read_object(path / "report.json", REPORT_LIMIT)
    actual = _sealed_review_report(path.parent / name, path / "manifest.json")
    if actual != report or ref.get("training_receipt_sha256") != actual["sealed_training"]["training_receipt_sha256"]:
        raise ValueError("冻结候选复验报告不一致")
    return {"path": path, "report": report, "verified": True}


def portfolio_experiment(
    workspace: Path,
    manifest_path: Path | None,
    *,
    study: bool = False,
    study_path: Path | None = None,
    overrides: dict | None = None,
) -> dict:
    from .independent_validation import _contained
    from .portfolio import MAX_ASSETS, ROTATION, SCHEMA, default_study, load_portfolio, write_demo
    from .strategy_research import read_object

    out = new_run(workspace, "portfolio")
    if manifest_path is None:
        manifest = write_demo(out)
    else:
        original = read_object(manifest_path)
        entries = original.get("assets")
        if original.get("schema") != SCHEMA or type(entries) is not list or not 2 <= len(entries) <= MAX_ASSETS:
            raise ValueError("无效组合清单")
        # Validate all original files before freezing only authorized inputs.
        load_portfolio(manifest_path)
        out.mkdir()
        (out / "original-manifest.json").write_bytes(encoded(original))
        root = manifest_path.resolve().parent
        for i, entry in enumerate(entries):
            source = _contained(root, entry["csv"], entry["sha256"], 32 * 1024 * 1024)
            local = f"asset-{i}.csv"
            (out / local).write_bytes(source.read_bytes())
            entry["csv"] = local
        manifest = out / "manifest.json"
        manifest.write_bytes(encoded(original))
    if overrides:
        if set(overrides) - {"allocation_mode", "rebalance_every", "max_asset_weight", "risk_lookback"}:
            raise ValueError("未知组合设置")
        obj = read_object(manifest)
        (out / "before-ui-overrides.json").write_bytes(encoded(obj))
        obj.update(overrides)
        manifest.write_bytes(encoded(obj))
        load_portfolio(manifest)
    if study:
        spec = read_object(study_path) if study_path else default_study()
        frozen = read_object(manifest)
        if not study_path and frozen["allocation_mode"] == ROTATION:
            spec["modes"].append(ROTATION)
            spec["rebalance_intervals"] = [frozen["rebalance_every"]]
        (out / "study.json").write_bytes(encoded(spec))
        invoke("portfolio-study", "--manifest", manifest, "--study", out / "study.json", "--out", out / "report.json")
    else:
        invoke("portfolio-run", "--manifest", manifest, "--out", out / "report.json")
    return reopen_portfolio(out)


def reopen_portfolio(path: Path) -> dict:
    from .portfolio import REPORT_SCHEMA, STUDY_SCHEMA
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择组合研究运行目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    if report["schema"] == STUDY_SCHEMA:
        invoke(
            "verify-portfolio-study",
            "--manifest",
            path / "manifest.json",
            "--study",
            path / "study.json",
            "--report",
            path / "report.json",
        )
    elif report["schema"] == REPORT_SCHEMA:
        invoke("verify-portfolio", "--manifest", path / "manifest.json", "--report", path / "report.json")
    else:
        raise ValueError("未知组合研究格式")
    return {"path": path, "report": report, "verified": True}


def mining_experiment(
    workspace: Path, csv: Path | None, profile: Path | None, catalog_path: Path | None, config: Config
) -> dict:
    from .factor_mining import default_mining_catalog, enumerate_candidates
    from .strategy_research import read_object

    if profile and not csv:
        raise ValueError("市场规则必须配套训练行情 CSV")
    catalog = read_object(catalog_path) if catalog_path else default_mining_catalog()
    normalized, _ = enumerate_candidates(catalog)
    data = load_market(csv, load_profile(profile)) if profile else load(csv) if csv else None
    out = new_run(workspace, "mining")
    out.mkdir()
    (out / "catalog.json").write_bytes(encoded(normalized))
    args = []
    if profile:
        (out / "training.csv").write_bytes(data.snapshot.raw)
        (out / "profile.json").write_bytes(encoded(data.profile.__dict__))
        args.extend(["--csv", out / "training.csv", "--profile", out / "profile.json"])
    elif csv:
        (out / "training.csv").write_bytes(data.raw)
        args.extend(["--csv", out / "training.csv"])
    options = ["factor-mine", "--catalog", out / "catalog.json", "--out", out / "report.json", *args]
    for field in Config.__dataclass_fields__:
        if profile and field in {"fee_fixed", "fee_bps"}:
            continue
        options.extend(["--" + field.replace("_", "-"), getattr(config, field)])
    invoke(*options)
    return reopen_mining(out)


def reopen_mining(path: Path) -> dict:
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择策略结构挖掘运行目录")
    report = read_object(path / "report.json", REPORT_LIMIT)
    args = []
    if report["source"] in {"market_profile", "user_csv"}:
        args.extend(["--csv", path / "training.csv"])
    if report["source"] == "market_profile":
        args.extend(["--profile", path / "profile.json"])
    if read_object(path / "catalog.json") != report["catalog"]:
        raise ValueError("挖掘目录与报告不一致")
    invoke("verify-mining", "--report", path / "report.json", *args)
    return {"path": path, "report": report, "verified": True}


def compose_portfolio_experiment(workspace: Path, plan_path: Path | None) -> dict:
    out = new_run(workspace, "composed")
    if plan_path is None:
        plan = Path(invoke("portfolio-compose-demo", "--out", new_run(workspace, "composed-input"))["plan"])
    else:
        plan = plan_path
    receipt = invoke("portfolio-compose", "--plan", plan, "--out", out)
    return {"path": out, "commitment": receipt, "report": None, "verified": True}


def run_composed_portfolio(path: Path) -> dict:
    from .strategy_research import REPORT_LIMIT, read_object

    status = invoke("portfolio-compose-status", "--bundle", path)
    receipt = invoke("portfolio-compose-run", "--bundle", path, "--commitment", status["commitment_sha256"])
    invoke("verify-composed-portfolio", "--bundle", path, "--commitment", status["commitment_sha256"])
    return {
        "path": path,
        "commitment": status,
        "receipt": receipt,
        "report": read_object(path / "result.json", REPORT_LIMIT),
        "verified": True,
    }


def reopen_composed_portfolio(path: Path) -> dict:
    from .strategy_research import REPORT_LIMIT, read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择已冻结的组合清单")
    status = invoke("portfolio-compose-status", "--bundle", path)
    report = None
    if (path / "result.json").is_file():
        invoke("verify-composed-portfolio", "--bundle", path, "--commitment", status["commitment_sha256"])
        report = read_object(path / "result.json", REPORT_LIMIT)
    return {"path": path, "commitment": status, "report": report, "verified": True}


def _committed_training(path: Path):
    import re

    from .strategy_research import read_object

    ref = path / "training-ref.json"
    if not ref.exists():
        return None
    data = read_object(ref)
    name = data.get("directory")
    if type(name) is not str or not re.fullmatch(r"explore-[a-f0-9]{64}", name):
        raise ValueError("无效冻结训练路径")
    training = path.parent / name
    report = reopen_exploration(training)["report"]
    if report["sealed"] is None or report["sealed"]["training_receipt_sha256"] != data.get("training_receipt_sha256"):
        raise ValueError("冻结训练回执不一致")
    return report


def commit_external_experiment(workspace: Path, manifest_path: Path, training: Path | None = None) -> dict:
    from .external_commitment import create_commitment

    trained = None
    if training is not None:
        if training.parent.resolve() != workspace.resolve() or training.is_symlink():
            raise ValueError("请选择同一工作区内的冻结训练")
        trained = reopen_exploration(training)["report"]
        if not trained["sealed"] or not trained["sealed"]["review_hypothesis"]:
            raise ValueError("需要合格冻结训练候选")
    out = _freeze_external(workspace, manifest_path, kind="committed-external")
    if trained is not None:
        (out / "training-ref.json").write_bytes(
            encoded(
                {"directory": training.name, "training_receipt_sha256": trained["sealed"]["training_receipt_sha256"]}
            )
        )
    commitment = create_commitment(out / "commitment.sqlite", out / "manifest.json", sealed_training=trained)
    (out / "commitment.json").write_bytes(encoded(commitment))
    return {"path": out, "commitment": commitment, "receipt": None, "verified": True}


def reopen_committed_external(path: Path, *, evaluate=False) -> dict:
    from .external_commitment import (
        create_commitment,
        evaluate_commitment,
        read_commitment,
        read_first_result,
        verify_commitment,
    )
    from .strategy_research import read_object

    if path.is_symlink() or not path.is_dir():
        raise ValueError("请选择已冻结的外部验证目录")
    db = path / "commitment.sqlite"
    trained = _committed_training(path)
    c = read_commitment(db)
    if read_object(path / "commitment.json") != c:
        raise ValueError("本地承诺文件和账本不一致")
    if create_commitment(db, path / "manifest.json", sealed_training=trained) != c:
        raise ValueError("冻结外部文件或训练证据不一致")
    key = c["commitment_sha256"]
    receipt = (
        evaluate_commitment(db, path / "manifest.json", key, sealed_training=trained)
        if evaluate
        else read_first_result(db, key)
    )
    if receipt is not None and not verify_commitment(db, path / "manifest.json", key, sealed_training=trained):
        raise ValueError("首次结果复验失败")
    return {"path": path, "commitment": c, "receipt": receipt, "verified": True}


def swap_experiment(workspace: Path, manifest: Path | None):
    from .strategy_research import read_object

    out = new_run(workspace, "swap-research")
    out.mkdir()
    target = out / "manifest.json"
    if manifest is None:
        invoke("swap-demo", "--out", target)
    else:
        target.write_bytes(encoded(read_object(manifest, 8 * 1024 * 1024)))
    invoke("swap-research", "--manifest", target, "--out", out / "report.json")
    return reopen_swap(out)


def reopen_swap(path: Path):
    invoke("verify-swap", "--manifest", path / "manifest.json", "--report", path / "report.json")
    return {"path": path, "report": read_json(path / "report.json"), "verified": True}


def swap_learning(path: Path, db: Path, *, budget=3):
    return invoke(
        "swap-learn",
        "--manifest",
        path / "manifest.json",
        "--report",
        path / "report.json",
        "--db",
        db,
        "--budget",
        budget,
    )


def vps_spot_experiment(workspace: Path, history: Path | None, plan: Path | None, receipt: Path | None):
    from .vps_bridge import _bytes, _json, spot_result

    out = new_run(workspace, "vps-spot")
    if history is None and plan is None and receipt is None:
        invoke("vps-reference-demo", "--out", out)
    else:
        if history is None or plan is None:
            raise ValueError("历史文件与固定计划必须同时提供")
        # Validate source before copying anything. Raw files stay in the local workspace.
        spot_result(history, plan, receipt, receipt.parent if receipt else None)
        out.mkdir(mode=0o700)
        for src, name in ((history, "history.json"), (plan, "plan.json")):
            (out / name).write_bytes(_bytes(src))
        if receipt:
            receipt_raw = _bytes(receipt, 2 * 1024 * 1024)
            r = _json(receipt_raw)
            capture = out / "capture"
            capture.mkdir(mode=0o700)
            for page in r["pages"]:
                name = page["filename"]
                if Path(name).name != name or name in {"", ".", ".."}:
                    raise ValueError("invalid capture filename")
                (capture / name).write_bytes(_bytes(receipt.parent / name, 1_000_000))
            (out / "receipt.json").write_bytes(receipt_raw)
    args = (
        ("--receipt", out / "receipt.json", "--capture-dir", out / "capture")
        if (out / "receipt.json").is_file()
        else ()
    )
    invoke(
        "vps-spot-study",
        "--history",
        out / "history.json",
        "--plan",
        out / "plan.json",
        "--out",
        out / "report.json",
        *args,
    )
    return reopen_vps_spot(out)


def reopen_vps_spot(path: Path):
    args = (
        ("--receipt", path / "receipt.json", "--capture-dir", path / "capture")
        if (path / "receipt.json").is_file()
        else ()
    )
    invoke(
        "verify-vps-spot",
        "--history",
        path / "history.json",
        "--plan",
        path / "plan.json",
        "--report",
        path / "report.json",
        *args,
    )
    return {"path": path, "report": read_json(path / "report.json"), "verified": True}


def vps_audit_experiment(
    workspace: Path, fills: Path | None, contracts: Path | None, provenance: Path | None, initial_equity: str
):
    from .vps_bridge import _bytes, audit_result

    out = new_run(workspace, "vps-audit")
    eq = float(initial_equity) if initial_equity.strip() else None
    if fills is None and contracts is None and provenance is None:
        invoke("vps-reference-demo", "--out", out)
        eq = 100 if eq is None else eq
    else:
        if fills is None or contracts is None:
            raise ValueError("成交与合约规格必须同时提供")
        audit_result(fills, contracts, provenance, eq)
        out.mkdir(mode=0o700)
        (out / "fills.json").write_bytes(_bytes(fills))
        (out / "contracts.json").write_bytes(_bytes(contracts))
        if provenance:
            (out / "provenance.json").write_bytes(_bytes(provenance))
    (out / "settings.json").write_bytes(encoded({"initial_equity": eq}))
    args = _vps_audit_args(out, eq)
    invoke(
        "vps-fill-audit",
        "--fills",
        out / "fills.json",
        "--contracts",
        out / "contracts.json",
        "--out",
        out / "report.json",
        *args,
    )
    return reopen_vps_audit(out)


def _vps_audit_args(path, eq):
    args = ["--provenance", path / "provenance.json"] if (path / "provenance.json").is_file() else []
    if eq is not None:
        args += ["--initial-equity", eq]
    return args


def reopen_vps_audit(path: Path):
    eq = read_json(path / "settings.json")["initial_equity"]
    invoke(
        "verify-vps-audit",
        "--fills",
        path / "fills.json",
        "--contracts",
        path / "contracts.json",
        "--report",
        path / "report.json",
        *_vps_audit_args(path, eq),
    )
    return {"path": path, "report": read_json(path / "report.json"), "verified": True}


def swap_window_experiment(workspace: Path, manifest: Path | None, plan: Path | None):
    from .strategy_research import read_object

    out = new_run(workspace, "swap-window")
    if manifest is None and plan is None:
        invoke("swap-window-demo", "--out", out)
    else:
        if manifest is None or plan is None:
            raise ValueError("合约数据清单和固定分窗计划须配套")
        out.mkdir(mode=0o700)
        (out / "manifest.json").write_bytes(encoded(read_object(manifest, 8 * 1024 * 1024)))
        (out / "plan.json").write_bytes(encoded(read_object(plan)))
    invoke(
        "swap-window-study",
        "--manifest",
        out / "manifest.json",
        "--plan",
        out / "plan.json",
        "--out",
        out / "report.json",
    )
    return reopen_swap_window(out)


def reopen_swap_window(path: Path):
    invoke(
        "verify-swap-window",
        "--manifest",
        path / "manifest.json",
        "--plan",
        path / "plan.json",
        "--report",
        path / "report.json",
    )
    return {"path": path, "report": read_json(path / "report.json"), "verified": True}
