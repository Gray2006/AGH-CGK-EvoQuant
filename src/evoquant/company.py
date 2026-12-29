"""Offline adapters for SEC Company Facts, issuer RSS and peer comparisons."""

import argparse
import json
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from statistics import median
from xml.etree import ElementTree

from .briefing import _number, _text, assess
from .market import _utc
from .report import digest, encoded


def valuation(rows, symbol, cutoff):
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("最多 200 条估值观测")
    latest = {}
    seen = set()
    for r in rows:
        if not isinstance(r, dict) or set(r) != {
            "symbol",
            "industry",
            "currency",
            "available",
            "source",
            "market_cap",
            "annual_profit",
            "equity",
        }:
            raise ValueError("估值字段错误")
        for key in ("symbol", "industry", "currency", "source", "available"):
            _text(r[key])
        _number(r["market_cap"], 1, 1e20)
        for k in ("annual_profit", "equity"):
            _number(r[k], -1e20, 1e20)
        t = _utc(r["available"])
        if t > cutoff or cutoff - t > timedelta(days=30):
            continue
        name = r["symbol"]
        if (name, t) in seen:
            raise ValueError("同一标的估值时间重复")
        seen.add((name, t))
        if name not in latest or r["available"] > latest[name]["available"]:
            latest[name] = r
    if symbol not in latest:
        return None
    own = latest[symbol]
    peers = [
        r
        for r in latest.values()
        if r["symbol"] != symbol and r["industry"] == own["industry"] and r["currency"] == own["currency"]
    ]
    result = {"industry": own["industry"], "issuer": own, "peers": sorted(peers, key=lambda r: r["symbol"])}
    for key, denom in (("pe", "annual_profit"), ("pb", "equity")):
        x = own["market_cap"] / own[denom] if own[denom] > 0 else None
        values = [p["market_cap"] / p[denom] for p in peers if p[denom] > 0]
        mid = median(values) if len(values) >= 2 else None
        result[key] = {
            "multiple": round(x, 2) if x else None,
            "median": round(mid, 2) if mid else None,
            "n": len(values),
            "premium_pct": round((x / mid - 1) * 100, 2) if mid and x else None,
        }
    return result


def stamp(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rss(raw, received):
    if len(raw) > 2_000_000 or "<!DOCTYPE" in raw.decode("utf-8-sig").upper() or b"\x00" in raw:
        raise ValueError("RSS 必须为无 DTD 的 UTF-8 文件")
    channel = ElementTree.fromstring(raw.decode("utf-8-sig")).find("channel")
    if channel is None:
        raise ValueError("需要 RSS 2.0 channel")
    source = _text(channel.findtext("title"), 120)
    events = []
    for item in channel.findall("item"):
        published = parsedate_to_datetime(_text(item.findtext("pubDate")))
        if published.tzinfo is None or published > received:
            raise ValueError("新闻时间缺少时区或晚于接收时间")
        article = item.findtext("guid") or item.findtext("link") or item.findtext("title")
        key = digest(encoded([source, article]))
        if received >= published + timedelta(days=30):
            continue
        events.append(
            {
                "axis": "news",
                "id": "rss-" + key,
                "source": source,
                "title": _text(item.findtext("title")),
                "published": stamp(published),
                "available": stamp(received),
                "expires": stamp(published + timedelta(days=30)),
                "impact": None,
            }
        )
    return events


def sec(raw, cik, received):
    """Match a complete 10-K accession, period and currency without mixing revisions."""
    data = json.loads(raw)
    if str(data["cik"]).zfill(10) != cik or not cik.isdigit() or len(cik) != 10:
        raise ValueError("CIK 与 SEC 报告不匹配")
    facts = data["facts"]["us-gaap"]
    by_period = {}
    for tag in (
        "NetIncomeLoss",
        "NetCashProvidedByUsedInOperatingActivities",
        "Assets",
        "Liabilities",
        "StockholdersEquity",
    ):
        for row in facts.get(tag, {}).get("units", {}).get("USD", []):
            if row["form"] not in ("10-K", "10-K/A"):
                continue
            filed = date.fromisoformat(row["filed"])
            end = date.fromisoformat(row["end"])
            if filed >= received.date() or end > filed:
                continue
            if (
                tag in ("NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities")
                and not 350 <= (end - date.fromisoformat(row["start"])).days <= 380
            ):
                continue
            key = (end, filed, row["accn"])
            entry = by_period.setdefault(key, {})
            val = _number(row["val"], -1e20, 1e20)
            if tag in entry and entry[tag] != val:
                raise ValueError("同一财报指标存在歧义")
            entry[tag] = val
    for (end, filed, accession), values in sorted(by_period.items(), reverse=True):
        if len(values) != 5:
            continue
        if values["Assets"] <= 0 or values["StockholdersEquity"] <= 0:
            raise ValueError("资产或净资产非正，无法应用常规财务模型")
        published = datetime.combine(filed + timedelta(days=1), datetime.min.time(), UTC)
        expires = published + timedelta(days=460)
        if received >= expires:
            break
        return {
            "axis": "company",
            "id": "sec-" + accession,
            "source": f"SEC {cik} / {accession}",
            "title": f"{data['entityName']} · {end} 年报 (USD)",
            "published": stamp(published),
            "available": stamp(received),
            "expires": stamp(expires),
            "roe_pct": round(100 * values["NetIncomeLoss"] / values["StockholdersEquity"], 3),
            "debt_pct": round(100 * values["Liabilities"] / values["Assets"], 3),
            "operating_cash_flow": values["NetCashProvidedByUsedInOperatingActivities"],
        }
    raise ValueError("没有截止日可用且字段完整的近期美元年报")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("brief", "out", "sec", "rss", "peers", "cninfo", "annual"):
        parser.add_argument("--" + name, type=Path, required=name in ("brief", "out"))
    parser.add_argument("--received", required=True)
    parser.add_argument("--cik")
    args = parser.parse_args()
    raw = args.brief.read_bytes()
    assess(raw)
    feed = json.loads(raw.decode("utf-8-sig"))
    received = _utc(args.received)
    if received > _utc(feed["as_of"]):
        parser.error("接收时间不能晚于快照截止时间")
    if args.cninfo or args.annual:
        from .cn_disclosures import announcements, annual

        if feed["market"] != "CN_A":
            parser.error("A 股公告和年报需要 CN_A 快照")
        if args.cninfo:
            feed["events"].extend(announcements(args.cninfo.read_bytes(), feed["symbol"], received))
        if args.annual:
            feed["events"].append(annual(args.annual.read_bytes(), feed["symbol"], received))
    if args.sec:
        if not args.cik or feed["market"] != "US_EQUITY":
            parser.error("SEC 年报需要美股快照和十位 CIK")
        feed["events"].append(sec(args.sec.read_bytes(), args.cik, received))
    if args.rss:
        feed["events"].extend(rss(args.rss.read_bytes(), received))
    if args.peers:
        feed["valuations"] = json.loads(args.peers.read_bytes())
    payload = encoded(feed)
    assess(payload)
    with args.out.open("xb") as f:
        f.write(payload)


if __name__ == "__main__":
    main()
