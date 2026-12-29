"""Deterministic, self-contained output and byte-level replay."""

from __future__ import annotations

import hashlib
import html
import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot, parse, synthetic
from .engine import Config, Strategy, run

ARTIFACTS = ("market.csv", "results.json", "report.html")


def encoded(obj: object) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def render(results: dict, source: str) -> bytes:
    escape = html.escape
    metrics = [
        "end_equity",
        "net_pnl",
        "net_return",
        "max_drawdown",
        "fees",
        "slippage_cost",
        "annualized_volatility_252_assumption",
        "turnover_over_initial_cash",
        "fills",
        "risk_stopped",
    ]
    labels = {
        "end_equity": "期末权益",
        "net_pnl": "区间净损益",
        "net_return": "区间收益率",
        "max_drawdown": "收盘最大回撤",
        "fees": "累计手续费",
        "slippage_cost": "模拟滑点成本",
        "annualized_volatility_252_assumption": "年化波动率（252日）",
        "turnover_over_initial_cash": "成交额 / 初始资金",
        "fills": "模拟成交笔数",
        "risk_stopped": "风控停机",
    }
    names = {
        "cash": "现金对照",
        "hold": "目标仓位持有",
        "trend": "趋势策略",
        "trend_double_slippage": "趋势策略（双倍滑点）",
    }
    ratios = {"net_return", "max_drawdown", "annualized_volatility_252_assumption"}
    rows = []
    curves = []
    all_equities = [Decimal(r["equity"]) for s in results.values() for r in s["curve"]]
    minimum, maximum = min(all_equities), max(all_equities)
    span = maximum - minimum or Decimal(1)
    for (name, s), color in zip(results.items(), ("#167d89", "#677489", "#c1812a", "#b44142")):
        cells = []
        for metric in metrics:
            x = s["metrics"][metric]
            if isinstance(x, bool):
                x = "是" if x else "否"
            elif isinstance(x, str):
                x = f"{Decimal(x) * 100:.2f}%" if metric in ratios else f"{Decimal(x):,.2f}"
            cells.append(f"<td>{escape(str(x))}</td>")
        rows.append(f"<tr><th>{escape(names[name])}</th>{''.join(cells)}</tr>")
        points = []
        for i, row in enumerate(s["curve"]):
            x = 20 + i * 760 / (len(s["curve"]) - 1)
            y = 235 - float((Decimal(row["equity"]) - minimum) / span) * 215
            points.append(f"{x:.2f},{y:.2f}")
        curves.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>')
        curves.append(f'<text x="20" y="{260 + len(rows) * 18}" fill="{color}">{escape(names[name])}</text>')
    header = "".join(f"<th>{escape(labels[m])}</th>" for m in metrics)
    source_label = "程序生成的人工行情（非真实行情）" if source == "synthetic" else "用户提供的本地 CSV（未外部核实）"
    dates = results["cash"]["curve"]
    start, stop = dates[0]["date"], dates[-1]["date"]
    text = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>EvoQuant 离线模拟报告</title>
<style>body{{font:16px system-ui;margin:32px;background:#f6f7f9;color:#17233a}}h1{{font-size:30px}}
table{{border-collapse:collapse;background:white}}th,td{{padding:8px;border:1px solid #d6dde4;text-align:left}}
svg{{max-width:100%;background:white}}.warning{{background:#fff0d4;padding:12px;border-left:4px solid #ad7300}}
.scroll{{overflow-x:auto}}</style><h1>EvoQuant · 离线模拟研究</h1>
<p class="warning">Simulation only. Not a forecast, trading recommendation or real-market execution.
仅用于研究模拟，不是投资建议或真实交易。收盘信号最早下一开盘执行，成交为模拟假设；
未支持公司行为、税制、交易所日历或盘口。</p>
<p>数据：{source_label} · 区间：{start} 至 {stop} · 记录数：{len(dates)}</p>
<h2>净值曲线（统一刻度）</h2><p>权益范围：{minimum} 至 {maximum}；结束时持仓按收盘价标记，不强制清仓。</p>
<svg viewBox="0 0 800 340" role="img" aria-label="Equity curves">{"".join(curves)}</svg>
<h2>策略对照</h2><div class="scroll"><table><thead><tr><th>策略</th>{header}</tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<p>波动率按一年252条记录估算，换手为成交额/初始资金。
完整行情、假设、订单拒绝、逐笔成交和每日账本保存在 market.csv 与 results.json。</p>
</html>"""
    return text.encode()


def build(snapshot: Snapshot, config: Config, lookback: int, source: str) -> dict[str, bytes]:
    if source not in {"synthetic", "user_csv"}:
        raise ValueError("invalid input source")
    if source == "synthetic" and snapshot.raw != synthetic().raw:
        raise ValueError("synthetic source must match the built-in fixture")
    results = {name: run(snapshot, config, Strategy(name, lookback)) for name in ("cash", "hold", "trend")}
    # Identical comparator and risk constraints; double-slippage stress case.
    stress = asdict(config)
    stress["slippage_bps"] = format(Decimal(config.slippage_bps) * 2, "f")
    if Decimal(stress["slippage_bps"]) <= 1000:
        results["trend_double_slippage"] = run(snapshot, Config(**stress), Strategy("trend", lookback))
    files = {"market.csv": snapshot.raw, "results.json": encoded(results), "report.html": render(results, source)}
    manifest = {
        "schema": "evoquant.run/1",
        "engine_version": ENGINE_CONTRACT_VERSION,
        "source": source,
        "lookback": lookback,
        "config": asdict(config),
        "data_sha256": snapshot.sha256,
        "sha256": {name: digest(raw) for name, raw in files.items()},
        "limitations": [
            "single instrument",
            "daily observed bars",
            "no corporate actions",
            "no live execution",
            "no exchange calendar",
            "simulated previous-volume liquidity cap",
        ],
    }
    files["manifest.json"] = encoded(manifest)
    return files


def write_run(out: Path, snapshot: Snapshot, config: Config, lookback: int, source: str) -> dict:
    files = build(snapshot, config, lookback, source)
    out.mkdir(parents=True, exist_ok=False)
    for name in (*ARTIFACTS, "manifest.json"):  # commit marker written last
        with (out / name).open("xb") as f:
            f.write(files[name])
    return json.loads(files["manifest.json"])


def replay(manifest_path: Path) -> dict:
    if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 64 * 1024:
        raise ValueError("manifest must be a regular file of at most 64 KiB")
    raw_manifest = manifest_path.read_bytes()
    manifest = json.loads(raw_manifest)
    if not isinstance(manifest, dict):
        raise TypeError("manifest must be a JSON object")
    if manifest.get("schema") != "evoquant.run/1" or manifest.get("engine_version") != ENGINE_CONTRACT_VERSION:
        raise ValueError("unsupported schema or engine version")
    root = manifest_path.parent
    if set(manifest.get("sha256", {})) != set(ARTIFACTS):
        raise ValueError("invalid artifact manifest")
    # Read fixed filenames, never dereference file paths supplied by the manifest.
    files = {}
    for name in ARTIFACTS:
        path = root / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError(f"missing/oversized/non-regular artifact: {name}")
        raw = path.read_bytes()
        if digest(raw) != manifest["sha256"][name]:
            raise ValueError(f"artifact digest mismatch: {name}")
        files[name] = raw
    snapshot = parse(files["market.csv"])
    regenerated = build(snapshot, Config(**manifest["config"]), manifest["lookback"], manifest["source"])
    for name in ARTIFACTS:
        if files[name] != regenerated[name]:
            raise ValueError(f"recomputed output differs: {name}")
    if manifest != json.loads(regenerated["manifest.json"]):
        raise ValueError("manifest is inconsistent")
    return {"status": "VERIFIED", "input_sha256": snapshot.sha256, "artifacts": list(ARTIFACTS)}
