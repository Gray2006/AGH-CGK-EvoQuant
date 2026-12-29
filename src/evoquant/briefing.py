"""Point-in-time research context. No strategy, order or CGK inputs."""

import json
import re
from datetime import UTC, datetime

from .market import MARKETS, _utc
from .report import digest

LIMIT = 8 * 1024 * 1024
AXES = {
    "company": "公司财务",
    "news": "新闻事件",
    "policy": "政策监管",
    "geopolitics": "地缘政治",
    "industry": "行业竞争",
    "macro": "宏观环境",
}
SCHEMA = "evoquant.vps-brief/1"


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("JSON 字段重复")
        out[key] = value
    return out


def _text(x, size=160):
    if not isinstance(x, str) or not x.strip() or len(x) > size or not x.isprintable():
        raise ValueError("无效的来源、标题或标识")
    return x


def _number(x, low, high):
    if type(x) not in (int, float) or not low <= x <= high:
        raise ValueError("指标或事件影响超出范围")
    return x


def assess(raw, *, now=None, through=None):
    if len(raw) > LIMIT:
        raise ValueError("快照超过 8 MiB")
    try:
        feed = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("快照层级过深") from exc
    fields = {"schema", "market", "symbol", "name", "as_of", "events", "source"}
    if not isinstance(feed, dict) or set(feed) - {"history", "valuations"} != fields or feed["schema"] != SCHEMA:
        raise ValueError("需要 evoquant.vps-brief/1 快照")
    market = _text(feed["market"])
    if market not in MARKETS or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,80}", _text(feed["symbol"])):
        raise ValueError("未知市场或标的")
    cutoff = _utc(_text(feed["as_of"]))
    if cutoff > (now or datetime.now(UTC)):
        raise ValueError("快照时间晚于当前时间")
    if through is not None:
        cutoff = min(cutoff, _utc(through))
    if not isinstance(feed["events"], list) or len(feed["events"]) > 500:
        raise ValueError("最多 500 条证据")
    seen, groups = set(), {k: [] for k in AXES}
    excluded = 0
    base = {"id", "axis", "title", "source", "published", "available", "expires"}
    for e in feed["events"]:
        if not isinstance(e, dict) or _text(e.get("axis")) not in AXES:
            raise ValueError("未知评估维度")
        axis = e["axis"]
        if set(e) != base | ({"roe_pct", "debt_pct", "operating_cash_flow"} if axis == "company" else {"impact"}):
            raise ValueError("证据字段不符合接口规范")
        key = _text(e["id"], 80)
        if key in seen:
            raise ValueError("重复证据 ID")
        seen.add(key)
        for k in ("title", "source"):
            _text(e[k])
        published, available, expires = (_utc(_text(e[k])) for k in ("published", "available", "expires"))
        if not published <= available < expires:
            raise ValueError("证据时间顺序错误")
        if axis == "company":
            roe = _number(e["roe_pct"], -10000, 10000)
            debt = _number(e["debt_pct"], 0, 10000)
            cash = _number(e["operating_cash_flow"], -1e20, 1e20)
            votes = [(roe > 0) - (roe < 0), (debt < 50) - (debt > 70), (cash > 0) - (cash < 0)]
            score = 100 * sum(votes) / 3
        else:
            score = None if axis == "news" and e["impact"] is None else _number(e["impact"], -100, 100)
        if through is not None and available > cutoff:
            continue
        if not available <= cutoff < expires:
            excluded += 1
            continue
        groups[axis].append({**e, "score": None if score is None else round(score, 2)})
    axes = []
    for axis, label in AXES.items():
        items = sorted(groups[axis], key=lambda x: (x["published"], x["available"], x["id"]), reverse=True)
        if axis == "company":
            excluded += max(0, len(items) - 1)
            items = items[:1]
        scores = [x["score"] for x in items if x["score"] is not None]
        axes.append(
            {
                "key": axis,
                "label": label,
                "score": round(sum(scores) / len(scores), 1) if scores else None,
                "count": len(items),
                "conflict": bool(scores and min(scores) < 0 < max(scores)),
                "items": items,
            }
        )
    result = {
        "schema": "evoquant.assessment/1",
        "symbol": feed["symbol"],
        "market": market,
        "name": _text(feed["name"], 80),
        "source": _text(feed["source"]),
        "as_of": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": digest(raw),
        "axes": axes,
        "excluded": excluded,
        "coverage": sum(bool(a["count"]) for a in axes),
        "has_history": "history" in feed,
        "automatic_deployment": False,
    }
    if "valuations" in feed:
        from .company import valuation

        result["valuation"] = valuation(feed["valuations"], feed["symbol"], cutoff)
    from .research_review import summary

    result["summary"] = summary(result)
    return result, feed.get("history")


def demo():
    from .report import encoded

    events = []
    for i, (axis, title, value) in enumerate(
        [
            ("company", "年度财务摘要", 0),
            ("news", "新产品进入试用阶段", 45),
            ("policy", "行业信息披露要求提高", -25),
            ("geopolitics", "部分供应线路运输时间延长", -54),
            ("industry", "下游订单回暖", 62),
            ("macro", "融资成本小幅回落", 28),
            ("news", "部分项目交付延期", -30),
        ]
    ):
        event = {
            "id": f"sample-{i}",
            "axis": axis,
            "title": title,
            "source": "模拟材料 " + str(i + 1),
            "published": f"2025-03-{20 + i}T08:00:00Z",
            "available": f"2025-03-{20 + i}T09:00:00Z",
            "expires": "2025-06-30T00:00:00Z",
        }
        if axis == "company":
            event.update(roe_pct=12.4, debt_pct=56, operating_cash_flow=8600000)
        else:
            event.update(impact=value)
        events.append(event)
    return encoded(
        {
            "schema": SCHEMA,
            "market": "CN_A",
            "symbol": "DEMO",
            "name": "远帆智造（虚构）",
            "source": "人工演示",
            "as_of": "2025-03-31T08:00:00Z",
            "events": events,
            "valuations": [
                {
                    "symbol": name,
                    "industry": "工业设备",
                    "currency": "CNY",
                    "available": "2025-03-30T12:00:00Z",
                    "source": "人工演示",
                    "market_cap": cap,
                    "annual_profit": income,
                    "equity": equity,
                }
                for name, cap, income, equity in [
                    ("DEMO", 180000000, 10000000, 80000000),
                    ("PEER-A", 200000000, 10000000, 100000000),
                    ("PEER-B", 240000000, 10000000, 120000000),
                ]
            ],
        }
    )
