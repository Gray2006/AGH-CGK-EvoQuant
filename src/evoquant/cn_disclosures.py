"""Issuer-scoped local CNINFO announcements and normalized A-share annual reports."""

import csv
import io
import json
import re
from datetime import UTC, date, datetime, timedelta

from .briefing import _text


def _stamp(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _code(symbol):
    if not re.fullmatch(r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?", symbol):
        raise ValueError("A 股代码应为六位数字，可附交易所后缀")
    return symbol[:6]


def announcements(raw, symbol, received):
    code = _code(symbol)
    entries = json.loads(raw)["announcements"]
    if not isinstance(entries, list) or len(entries) > 1000:
        raise ValueError("公告应为最多 1000 条的列表")
    events = []
    for row in entries:
        if row["secCode"] != code:
            continue
        ms = row["announcementTime"]
        if type(ms) != int or not 0 < ms <= int(received.timestamp() * 1000):
            raise ValueError("公告时间缺失或晚于接收时间")
        published = datetime.fromtimestamp(ms // 1000, UTC)
        expires = published + timedelta(days=90)
        if expires <= received:
            continue
        key = _text(str(row["announcementId"]), 40)
        if not key.isdigit():
            raise ValueError("公告编号无效")
        title = re.sub("</?em>", "", row["announcementTitle"], flags=re.IGNORECASE)
        events.append(
            {
                "axis": "news",
                "source": f"巨潮资讯 {code} / {key}",
                "title": _text(title),
                "id": "cninfo-" + key,
                "published": _stamp(published),
                "available": _stamp(received),
                "expires": _stamp(expires),
                "impact": None,
            }
        )
    return events


def annual(raw, symbol, received):
    code = _code(symbol)
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if reader.fieldnames != [
        "code",
        "end",
        "published",
        "filing",
        "net_income",
        "equity",
        "assets",
        "liabilities",
        "operating_cash_flow",
    ]:
        raise ValueError("年报 CSV 列名不匹配")
    rows = []
    for row in reader:
        if row["code"] != code:
            continue
        filed = datetime.strptime(row["published"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        end = date.fromisoformat(row["end"])
        if filed > received:
            continue
        if (end.month, end.day) != (12, 31) or filed.date() <= end:
            raise ValueError("需要已披露的完整自然年年报")
        rows.append((end, filed, row))
    if not rows:
        raise ValueError("未找到接收时可用的目标年报")
    end, filed, r = max(rows, key=lambda x: x[:2])
    if sum(x[:2] == (end, filed) for x in rows) > 1:
        raise ValueError("同一报告期与披露时间存在重复记录")
    expires = filed + timedelta(days=460)
    if received >= expires:
        raise ValueError("年报已过期")
    assets, equity = float(r["assets"]), float(r["equity"])
    if not 0 < assets <= 1e20 or not 0 < equity <= 1e20:
        raise ValueError("总资产或净资产不适用此模型")
    key = _text(r["filing"], 40)
    return {
        "axis": "company",
        "id": f"annual-{code}-{key}",
        "source": f"A 股年报 {code} / {key}",
        "title": f"{end.year} 年度财务数据（人民币元）",
        "published": _stamp(filed),
        "available": _stamp(received),
        "expires": _stamp(expires),
        "roe_pct": round(float(r["net_income"]) / equity * 100, 3),
        "debt_pct": round(float(r["liabilities"]) / assets * 100, 3),
        "operating_cash_flow": float(r["operating_cash_flow"]),
    }
