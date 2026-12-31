"""Bounded shared desktop/online adapters for fixed market research contracts."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import market_scan as ms
from .report import encoded
from .research_dispatch import DESKTOP

STAGES = ("全市场排名审计", "T+1交易成本审计", "净收益模型审计", "共享资金组合审计", "板块因子对照审计")
HISTORICAL = "market-research-audit"
SNAPSHOT = "intraday-snapshot"
MINUTE_FEED = "minute-feed-audit"


def file_limit(action, key):
    if action in DESKTOP or action in ("shadow-service-enable","evidence-query","shadow-summary"):
        return {"cognition_input":2<<20}.get(key,0)
    if action in ("strategy-sleeve-allocation","strategy-sleeve-evaluate"):
        return {"allocation_plan":65536,"allocation_policy":65536,"allocation_report":64<<20}.get(key,0)
    if action == "company-analysis":
        return {"company_input":1<<20,"company_selection":64<<20,"company_allocation":64<<20}.get(key,0)
    if action == "quote-import-batch":
        return {"quote_batch":16<<20}.get(key,0)
    if action in ("retrospective-mainboard-audit","retrospective-mainboard-replay","retrospective-regimes"):
        return {"retro_manifest":65536}.get(key,0)
    if action in ("market-batch-audit","market-batch-import"):
        return {"batch_manifest":1<<20}.get(key,0)
    if action in ("ashare-selection","ashare-execution-model"):
        return {"scan_manifest":65536,"scan_roster":160<<20,"scan_bars":160<<20,"scan_report":100<<20}.get(key,0)
    if action in ("multi-asset-relative-audit", "multi-asset-relative-replay"):
        return {"relative_manifest": 65536, "relative_report": 64 << 20}.get(key, 0)
    if action in ("liquidity-flow-audit", "liquidity-teacher-replay"):
        return {"flow_manifest": 65536, "liquidity_report": 64 << 20}.get(key, 0)
    if action == "spot-teacher-replay":
        return {"spot_csv": 32 << 20, "spot_report": 64 << 20}.get(key, 0)
    if action == "multi-teacher-fusion":
        return {"scan_manifest": 65536, "scan_roster": 160 << 20, "scan_bars": 160 << 20,
                "teacher_bundle": 24 << 20, "scan_report": 100 << 20}.get(key, 0)
    if action == "winrate-distillation":
        return {"scan_manifest": 65536, "scan_roster": 160 << 20, "scan_bars": 160 << 20,
                "teacher_export": 8 << 20, "scan_report": 100 << 20}.get(key, 0)
    if action == MINUTE_FEED:
        return {
            "feed_manifest": 128 << 10,
            "feed_calendar": 512 << 10,
            "feed_batches": 16 << 20,
            "feed_prior": 2 << 20,
            "feed_verify": 2 << 20,
        }.get(key, 0)
    if action == "promotion-review" and key == "journal":
        return 256 << 20
    if action == "promotion-review" and key == "archive":
        return 160 << 20
    if action == "archive-strategy-learning" and key == "archive":
        return 160 << 20
    if action == "archive-strategy-learning" and key == "calendar":
        return 65536
    if action in ("market-scan", HISTORICAL) and key in ("scan_bars", "scan_roster"):
        return 160 << 20
    if action == HISTORICAL and key == "scan_report":
        return 100 << 20
    if action in (HISTORICAL, SNAPSHOT) and key == "scan_manifest":
        return 65536
    if action == SNAPSHOT and key in ("scan_bars", "scan_roster"):
        return 4 << 20
    if action == SNAPSHOT and key == "scan_report":
        return 8 << 20
    return 64 << 20


def _summary(report):
    schema = report["schema"]
    result = {k: report[k] for k in ("schema", "session", "dataset_kind", "warning") if k in report}
    if schema == "evoquant.market-ranking-audit/1":
        result.update(
            as_of=report["as_of"],
            coverage=report["coverage"][report["session"]],
            current_full_declared_coverage=report["current_full_declared_coverage"],
            targets={
                k: {
                    "rank_gate_pass": v["rank_gate_pass"],
                    "probability_gate_pass": v["probability_gate_pass"],
                    "holdout": v["holdout"],
                }
                for k, v in report["models"].items()
            },
        )
    elif schema == "evoquant.ranked-cohort-replay/1":
        result["targets"] = {
            k: {
                "rank_gate_pass": v["rank_gate_pass"],
                "proxy_policy_gate_pass": v["proxy_policy_gate_pass"],
                "costs": {
                    c: {"model": x["model"], "heuristic": x["heuristic"], "pass": x["pass"]}
                    for c, x in v["variants"].items()
                },
            }
            for k, v in report["targets"].items()
        }
    elif schema == "evoquant.net-return-policy/1":
        result.update(
            training=report["training"], policy_gate_pass=report["policy_gate_pass"], summaries=report["summaries"]
        )
    elif schema == "evoquant.persistent-portfolio/1":
        result.update(
            pre_holdout_calibration_approval=report["pre_holdout_calibration_approval"],
            blocked_reasons=report["blocked_reasons"],
            holdout_gate_for_future_only=report["holdout_gate_for_future_only"],
            research_performance_gate=report["research_performance_gate"],
            costs={
                k: {
                    a: x[a]
                    for a in (
                        "starting_cash",
                        "ending_cash",
                        "ending_positions",
                        "observed_ending_equity",
                        "fully_liquidated",
                        "fees",
                        "realized_return_if_flat",
                        "counts",
                    )
                }
                for k, x in report["variants"].items()
            },
        )
    elif schema == "evoquant.sector-effect-audit/1":
        result.update(
            as_of=report["as_of"],
            automatic_promotion=False,
            targets={
                k: {
                    "training_status": v["training_status"],
                    "holdout": v["paired_holdout"],
                    "regimes": {
                        r: {
                            "decision_dates": x["decision_dates"],
                            "status": x["status"],
                            "paired_lower": x["paired_lower"],
                            "paired_upper": x["paired_upper"],
                        }
                        for r, x in v["regimes"].items()
                    },
                }
                for k, v in report["models"].items()
            },
        )
    elif schema == "evoquant.intraday-snapshot/1":
        result.update(
            {
                k: report[k]
                for k in (
                    "as_of",
                    "phase",
                    "state",
                    "market",
                    "exchanges",
                    "both_batches_ok",
                    "source_timestamp_skew_seconds",
                    "batch_receipt_skew_seconds",
                    "unknown_sector_present",
                    "finalized_daily_research_eligible",
                    "intraday_model_validated",
                )
            }
        )
        result["sector_count"] = len(report["sectors"])
        # Detailed sectors are in the immutable artifact; top observed groups in display only.
        result["sectors"] = {
            k: v for k, v in sorted(report["sectors"].items(), key=lambda x: (-x[1]["expected"], x[0]))[:10]
        }
    else:
        raise ValueError("unsupported research output schema")
    return result


def execute(action, values, target: Path, *, recoverable=False):
    from . import market_rank_audit as ra

    if action not in (HISTORICAL, SNAPSHOT):
        raise ValueError("unapproved market audit action")
    cfg = json.loads(ms._read(values["scan_manifest"], 65536), object_pairs_hook=ra._unique)
    roster = ms._read(values["scan_roster"], file_limit(action, "scan_roster"))
    prices = ms._read(values["scan_bars"], file_limit(action, "scan_bars"))
    if action == SNAPSHOT:
        from .intraday_snapshot import evaluate
    else:
        mode = values["stage"]
        if mode == STAGES[0]:
            evaluate = ra.audit
        elif mode == STAGES[1]:
            from .ranked_cohort_replay import replay as evaluate
        elif mode == STAGES[2]:
            from .net_return_policy import evaluate
        elif mode == STAGES[3]:
            from .persistent_portfolio import evaluate
        elif mode == STAGES[4]:
            from .sector_effect_audit import audit as evaluate
        else:
            raise ValueError("unapproved historical research stage")
    report = evaluate(cfg, roster, prices)
    raw = encoded(report)
    prior = values.get("scan_report")
    if prior is not None and ms._read(prior, file_limit(action, "scan_report")) != raw:
        raise ValueError("审计报告复验不一致")
    reused = False
    if recoverable:
        if target.is_symlink():
            raise ValueError("controlled audit artifact is redirected")
        if target.exists():
            if ms._read(target, 100 << 20) != raw:
                raise ValueError("previous controlled audit artifact differs; inspect it locally")
            reused = True
        else:
            # Atomic publication without replacing prior files. The worker holds its
            # exclusive workspace lock and uses a unique job-derived target.
            temp = None
            try:
                with NamedTemporaryFile(dir=target.parent, prefix=target.name + ".", suffix=".part", delete=False) as f:
                    temp = Path(f.name)
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                os.link(temp, target)  # fails if target already exists; no clobber
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
    else:
        with target.open("xb") as f:
            f.write(raw)
    summary = _summary(report)
    summary.setdefault("session", cfg.get("session") or cfg["sessions"][-1])
    summary.setdefault("as_of", cfg["as_of"])
    return {
        "path": target,
        "verified": prior is not None or reused,
        "recovered_existing_artifact": reused,
        "source": "local authorized input",
        "report": summary,
    }


def execute_feed(values, target: Path):
    from . import minute_feed_audit as feed

    def read(key):
        return feed._read(values[key], file_limit(MINUTE_FEED, key))

    report = feed.audit(
        feed._json(read("feed_manifest")),
        read("feed_calendar"),
        read("feed_batches"),
        prior=feed._json(read("feed_prior")) if values["feed_prior"] else None,
    )
    raw = encoded(report)
    if len(raw) > feed.MAX_REPORT:
        raise ValueError("minute feed report exceeds size limit")
    prior = values["feed_verify"]
    if prior and read("feed_verify") != raw:
        raise ValueError("分钟数据审计报告复验不一致")
    with target.open("xb") as stream:
        stream.write(raw)
    source = report["audit"]
    summary = {
        "schema": report["schema"],
        **{
            key: source[key]
            for key in (
                "market",
                "dataset_kind",
                "as_of",
                "calendar_state_at_cutoff",
                "status",
                "totals",
                "batch_counts",
                "blockers",
                "declared_window_complete",
                "provider_access_verified",
                "full_market_verified",
                "live_feed_verified",
                "warning",
            )
        },
        "checkpoint": report["checkpoint"],
    }
    return {"path": target, "verified": prior is not None, "source": "local authorized input", "report": summary}


def rows(report):
    schema = report.get("schema")
    table = []

    def pct(x):
        return None if x is None else f"{x * 100:.2f}%"

    def gate(x):
        return "通过（历史研究）" if x else "未通过 / 未晋级"

    labels = {"limit_touch": "盘中触板", "limit_close": "收盘封板", "intraday_ge5": "盘中+5%", "close_ge5": "收盘+5%"}
    if schema == "evoquant.market-ranking-audit/1":
        for k, v in report["targets"].items():
            h = v["holdout"]
            table.append(
                {
                    "目标": labels[k],
                    "日期数": h.get("decision_dates", 0),
                    "模型命中": h.get("model_hits"),
                    "模型计划数": h.get("model_planned"),
                    "固定因子命中": h.get("heuristic_hits"),
                    "排名门槛": gate(v["rank_gate_pass"]),
                    "概率门槛": gate(v["probability_gate_pass"]),
                }
            )
    elif schema == "evoquant.ranked-cohort-replay/1":
        for k, v in report["targets"].items():
            for cost, x in v["costs"].items():
                m = x["model"]
                table.append(
                    {
                        "目标": labels[k],
                        "成本倍数": cost,
                        "完整组数": m["complete_cohorts"],
                        "未决槽位": m["unresolved_slots"],
                        "平均模拟净收益": pct(m["mean_all_cohort_net_return"]),
                        "策略晋级": gate(v["proxy_policy_gate_pass"]),
                    }
                )
    elif schema == "evoquant.net-return-policy/1":
        for k, v in report["summaries"].items():
            for c, x in v["variants"].items():
                table.append(
                    {
                        "区间": "校准" if k == "calibration" else "留出",
                        "成本倍数": c,
                        "已平仓代理": x["model"]["closed_fills"],
                        "主动现金槽位": x["intentional_cash_slots"],
                        "未决槽位": x["model"]["unresolved_slots"],
                        "完整模拟净收益": pct(x["model"]["mean_all_cohort_net_return"]),
                        "策略晋级": gate(report["policy_gate_pass"]),
                    }
                )
    elif schema == "evoquant.persistent-portfolio/1":
        for c, x in report["costs"].items():
            table.append(
                {
                    "成本倍数": c,
                    "买入代理": x["counts"]["buy"],
                    "卖出代理": x["counts"]["sell"],
                    "锁仓事件": x["counts"]["hold_locked"],
                    "期末现金": x["ending_cash"],
                    "期末可核实权益": x["observed_ending_equity"],
                    "仅平仓时模拟收益": pct(x["realized_return_if_flat"]),
                    "策略门槛": gate(report["research_performance_gate"]),
                }
            )
    elif schema == "evoquant.sector-effect-audit/1":
        regime_labels = {"weak": "弱势", "mixed": "混合", "strong": "强势", "unknown": "未知"}
        verdicts = {
            "insufficient_evidence": "证据不足",
            "paired_descriptive_advantage_full": "板块组描述性优势",
            "paired_descriptive_advantage_no_sector": "去板块组描述性优势",
            "paired_descriptive_inconclusive": "不确定",
        }
        for k, v in report["targets"].items():
            for regime, x in [("全部", v["holdout"]), *v["regimes"].items()]:
                table.append(
                    {
                        "目标": labels[k],
                        "市场状态": regime_labels.get(regime, regime),
                        "日期数": x["decision_dates"],
                        "配对命中率差下界": pct(x["paired_lower"]),
                        "配对命中率差上界": pct(x["paired_upper"]),
                        "描述性结果": verdicts[x["status"]],
                        "自动晋级": "否",
                    }
                )
    elif schema == "evoquant.portfolio-shock/1":
        names = {
            "base": "基础成本",
            "double_cost": "双倍成本",
            "equal_hold_benchmark": "等权持有对照",
            "equal_hold_double_cost": "等权持有双成本",
        }
        verdicts = {
            "no_exposure": "无持仓暴露",
            "stress_limit_breached": "触及声明风控限值",
            "no_declared_snapshot_breach": "未触及声明快照限值（非安全保证）",
        }
        for variant, v in report["results"].items():
            for ident, case in v["scenarios"].items():
                table.append(
                    {
                        "对照": names[variant],
                        "冲击场景": ident,
                        "最大瞬时模拟损失": pct(float(case["worst_loss"])) if case["worst_loss"] is not None else None,
                        "冲击后最大回撤": pct(float(case["worst_drawdown"]))
                        if case["worst_drawdown"] is not None
                        else None,
                        "损失限值触及次数": case["loss_limit_breach_sessions"],
                        "权重限值触及次数": case["stressed_cap_breach_sessions"],
                        "状态": verdicts[case["status"]],
                    }
                )
    elif schema == "evoquant.minute-feed-audit/1":
        total = report["totals"]
        statuses = {
            "complete_declared_window": "声明窗口完整",
            "no_closed_minutes": "无已闭合分钟",
            "incomplete_or_disputed": "不完整/冲突",
            "awaiting_receipts": "等待接收",
        }
        table.append(
            {
                "市场": report["market"],
                "数据状态": statuses[report["status"]],
                "预期分钟槽": total["expected_slots"],
                "及时覆盖": pct(total["timely_coverage"]),
                "到期缺失": total["due_missing_slots"],
                "迟到": total["late_first_receipt_slots"],
                "冲突": total["disputed_slots"],
                "待接收": total["pending_missing_slots"],
                "已验证实时连接": "否",
            }
        )
    elif schema == "evoquant.intraday-snapshot/1":
        for k, v in [("主板合计", report["market"]), *report["exchanges"].items(), *report["sectors"].items()]:
            breadth = v["breadth"] or {}
            table.append(
                {
                    "范围": k,
                    "状态": {
                        "live_display_snapshot": "盘中快照（仅展示）",
                        "nonlive_session_snapshot": "非实时（午休/收盘）",
                        "stale_or_incomplete": "陈旧或不完整",
                    }[report["state"]],
                    "覆盖": pct(v["coverage"]),
                    "预期": v["expected"],
                    "有效": v["fresh"],
                    "陈旧": v["stale"],
                    "缺失": v["missing"],
                    "可用上涨数": breadth.get("positive"),
                    "可用下跌数": breadth.get("negative"),
                    "数据时点(UTC)": report["as_of"],
                }
            )
    return table
