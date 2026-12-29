"""Descriptive policy checks. Review never feeds holdout outcomes back to CGK."""

from decimal import Decimal


def robustness(reports):
    checks = []
    for report in reports:
        passed = 0
        windows = []
        for fold in report["folds"]:
            reasons = []
            if not fold["selected_candidate"]:
                reasons.append("训练弃权")
            for key, label in (("base", "基础"), ("double_cost", "双倍成本")):
                runs = fold["holdout"][key]
                c = runs["candidate"]
                if c["fills"] < 2 or c["risk_stopped"]:
                    reasons.append(label + "成交不足或触发风控")
                benchmark = max(Decimal(0), *(Decimal(runs[k]["net_return"]) for k in ("trend20", "hold")))
                if Decimal(c["net_return"]) <= benchmark:
                    reasons.append(label + "未跑赢现金、持有及趋势基准")
            passed += int(not reasons)
            windows.append({"end": fold["holdout_last"], "reasons": reasons})
        n = len(windows)
        checks.append(
            {
                "gap": report["parameters"]["gap"],
                "passed": passed,
                "windows": windows,
                "stable": n >= 3 and passed * 3 >= 2 * n and not windows[-1]["reasons"],
            }
        )
    enough = {c["gap"] for c in checks} == {1, 5} and all(len(c["windows"]) >= 3 for c in checks)
    return {
        "checks": checks,
        "status": "样本不足" if not enough else "可人工复核" if all(c["stable"] for c in checks) else "稳定性未通过",
        "automatic_adoption": False,
    }


def summary(report):
    """Report observed evidence separately from externally supplied judgements."""
    axes = report["axes"]
    counts = [a["label"] for a in axes if a["conflict"]]
    industry = next(a for a in axes if a["key"] == "industry")
    score = industry["score"]
    state = (
        "证据不足"
        if industry["count"] < 2
        else "信号分歧"
        if industry["conflict"]
        else ("偏强" if score > 0 else "偏弱" if score < 0 else "中性")
    )
    return {
        "industry": state,
        "industry_events": industry["count"],
        "conflicts": counts,
        "missing": [a["label"] for a in axes if not a["count"]],
        "unrated": sum(x["score"] is None for a in axes for x in a["items"]),
    }


def render_text(report):
    """Portable UTF-8 companion to the full deterministic JSON assessment."""
    s = report["summary"]
    lines = [
        f"{report['name']}   {report['market']} / {report['symbol']}",
        f"评估截止 {report['as_of']}    来源 {report['source']}",
        f"覆盖 {report['coverage']}/6    行业事件信号 {s['industry']}（{s['industry_events']} 条）",
        "意见分歧  " + ("、".join(s["conflicts"]) or "无"),
        "缺少证据  " + ("、".join(s["missing"]) or "无"),
    ]
    valuation = report.get("valuation")
    if valuation:
        lines.extend(["", f"同行比较   {valuation['industry']}"])
        for key, label in (("pe", "市盈率"), ("pb", "市净率")):
            metric = valuation[key]
            own, mid = metric["multiple"], metric["median"]
            lines.append(
                f"{label}  {own if own is not None else '不适用'}    同行中位数 {mid if mid is not None else '样本不足'}    同行 {metric['n']} 家"
            )
    for axis in report["axes"]:
        lines.extend(["", f"{axis['label']}   {axis['score'] if axis['score'] is not None else '无评分'}"])
        for item in axis["items"]:
            lines.append(f"  {item['available']}  {item['title']}  |  {item['source']}")
            if axis["key"] == "company":
                lines.append(
                    f"  ROE {item['roe_pct']}%   资产负债率 {item['debt_pct']}%   经营现金流 {item['operating_cash_flow']}"
                )
    if report.get("event_windows"):
        lines.extend(["", "事件后五日价格变动（未扣成本，不代表因果关系）"])
        for event in report["event_windows"]:
            lines.append(f"  {event['entry']} 至 {event['exit']}   {event['change_pct']}%   {event['title']}")
    if "robustness" in report:
        review = report["robustness"]
        lines.extend(["", "样本外稳定性   " + review["status"]])
        for check in review["checks"]:
            lines.append(f"隔离 {check['gap']} 日   通过 {check['passed']}/{len(check['windows'])}")
            for window in check["windows"]:
                lines.append("  " + window["end"] + "   " + ("、".join(window["reasons"]) or "通过"))
    for key in ("learning_wait", "probe_wait"):
        if key in report:
            lines.append(report[key])
    lines.extend(
        ["", "仅供研究。行业事件来自上游判断，历史观察不能证明未来收益。", "输入 SHA-256  " + report["sha256"]]
    )
    return ("\n".join(lines) + "\n").encode()
