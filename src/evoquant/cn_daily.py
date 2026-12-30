"""Calendar-driven A-share shortlists and local snapshot warnings. Never places orders."""

import argparse
import json
import time
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from statistics import correlation

from . import market_scan as scan
from .report import digest, encoded

CN = timezone(timedelta(hours=8))
LABELS = {"pre": "盘前", "post": "盘后", "live": "盘中"}


def read(path, limit=1_000_000):
    return scan._read(path, limit)


def shortlist(root, calendar, end, now, count, marks=None):
    folder = root / end
    if folder.is_symlink():
        raise ValueError("行情目录不能为符号链接")
    cfg = json.loads(read(folder / "manifest.json"))
    days = cfg["sessions"]
    index = calendar.index(end) + 1
    if days != calendar[max(0, index - len(days)) : index] or scan._stamp(cfg["as_of"]) > now:
        raise ValueError("交易日历不连续或数据尚未发布")
    roster = read(folder / "roster.csv", 160 * 1024**2)
    bars = read(folder / "bars.csv", 160 * 1024**2)
    sessions, members, data, late = scan._load(cfg, roster, bars)
    if marks is not None:
        marks.update(data[end])
    daily, coverage, _ = scan._market_features(cfg, sessions, members, data, late)
    cov = coverage[end]
    full = cfg["dataset_kind"] == "declared_full" and cfg["scope"] == "all" and cov["expected"] >= 3000
    prev = data[days[-2]]
    changes = [v.close / prev[k].close - 1 for k, v in data[end].items() if k in prev and scan._scope(k, cfg["scope"])]
    breadth = sum(x > 0 for x in changes) / max(len(changes), 1)
    reason = ""
    if cov["coverage"] < 0.95 or cov["feature_coverage"] < 0.8 or len(changes) < 0.9 * cov["expected"]:
        reason = "覆盖不足，暂停出票"
    elif breadth < 0.35 or sum(changes) / len(changes) <= -0.02:
        reason = "弱市，建议空仓观察"
    selected = []
    sectors = Counter()
    paths = []
    excluded = Counter()
    held = set()
    position_file = root / now.date().isoformat() / "holdings.json"
    if position_file.parent.is_symlink():
        raise ValueError("持仓目录不能为符号链接")
    if position_file.exists():
        book = json.loads(read(position_file))
        if not isinstance(book["symbols"], list) or scan._stamp(book["at"]) > now or len(book["symbols"]) > 100:
            raise ValueError("持仓快照时间或数量异常")
        held = {scan._symbol(k) for k in book["symbols"]}
        for k in sorted(held):
            if k not in members[end] or any(k not in data[d] for d in days[-11:]):
                reason = "持仓历史不足，暂停出票"
                break
            sectors[members[end][k][0]] += 1
            path = [data[b][k].close / data[a][k].close - 1 for a, b in pairwise(days[-11:])]
            if max(path) - min(path) < 1e-9:
                reason = "持仓波动数据不足，暂停出票"
                break
            paths.append(path)
    if not reason:
        for f in sorted(daily[end], key=lambda f: (-scan._heuristic(f, "close_ge5"), f.symbol)):
            symbol = f.symbol
            if symbol in held:
                continue
            b = data[end][symbol]
            score = scan._heuristic(f, "close_ge5")
            if score < 50 or f.raw[1] <= 0 or (b.upper and b.close >= b.upper - 1e-8):
                excluded["信号不足或封板"] += 1
                continue
            if sectors[f.sector] >= max(1, count // 3):
                excluded["行业上限"] += 1
                continue
            closes = [data[d][symbol].close for d in days[-11:]]
            path = [b / a - 1 for a, b in pairwise(closes)]
            if max(path) - min(path) < 1e-9 or any(abs(correlation(path, p)) >= 0.8 for p in paths):
                excluded["相关性过高或无波动"] += 1
                continue
            paths.append(path)
            sectors[f.sector] += 1
            selected.append(
                {
                    "symbol": symbol,
                    "sector": f.sector,
                    "score": round(score, 2),
                    "close": b.close,
                    "momentum5": round(f.raw[1], 5),
                    "volume_ratio": round(f.raw[3], 2),
                }
            )
            if len(selected) >= count:
                break
    if not selected and not reason:
        reason = "无合格候选，保持现金"
    return {
        "basis": end,
        "held": sorted(held),
        "as_of": cfg["as_of"],
        "scope": cfg["scope"],
        "dataset": cfg["dataset_kind"],
        "full_declared": full and cov["feature_coverage"] >= 0.8 and cov["coverage"] >= 0.95,
        "source": cfg["source"],
        "roster_source": cfg["roster_source"],
        "coverage": cov,
        "breadth": round(breadth, 4),
        "reason": reason,
        "candidates": selected,
        "excluded": dict(excluded),
        "inputs": [digest(encoded(cfg)), digest(roster), digest(bars)],
    }


def warnings(root, day, now, selected, held):
    folder = root / day
    if folder.is_symlink():
        raise ValueError("行情目录不能为符号链接")
    packet = json.loads(read(folder / "quotes.json", 4_000_000))
    if not isinstance(packet, dict):
        raise TypeError("行情必须为对象")
    holdings = packet.get("holdings", [])
    if not isinstance(holdings, list) or len(holdings) > 100:
        raise ValueError("持仓名单无效")
    symbols = set(held) | {scan._symbol(k) for k in holdings} | {x["symbol"] for x in selected}
    quotes = packet["quotes"]
    if not isinstance(quotes, dict):
        raise TypeError("行情格式无效")
    alerts = []
    for symbol in sorted(symbols):
        q = quotes.get(symbol)
        if q is None:
            alerts.append({"symbol": symbol, "reason": "行情缺失"})
            continue
        try:
            stamp = scan._stamp(q["at"])
            local = stamp.astimezone(CN)
            if (
                not 0 <= (now - stamp).total_seconds() <= 60
                or local.date().isoformat() != day
                or phase(local) != "live"
            ):
                alerts.append({"symbol": symbol, "reason": "行情过期或时间异常"})
                continue
            last, base, high = [scan._num(q[k], positive=True) for k in ("last", "prev_close", "high")]
            if high < last:
                raise ValueError("最高价小于现价")
        except (ValueError, TypeError, KeyError):
            alerts.append({"symbol": symbol, "reason": "行情字段异常"})
            continue
        for code, hit in (
            ("较昨收下跌≥3%", last <= base * 0.97),
            ("高位回落≥2%", last <= high * 0.98),
            ("较昨收上涨≥5%", last >= base * 1.05),
        ):
            if hit:
                alerts.append({"symbol": symbol, "reason": code, "price": last, "at": q["at"]})
    return alerts


def phase(local):
    hm = local.strftime("%H:%M")
    if "09:30" <= hm < "11:30" or "13:00" <= hm < "15:00":
        return "live"
    if "08:00" <= hm < "09:30":
        return "pre"
    if hm >= "15:00":
        return "post"
    return None


def run(root, now=None, count=6, cache=None, tracking=None):
    now = (now or datetime.now(UTC)).astimezone(CN)
    day = now.date().isoformat()
    calendar = json.loads(read(root / "calendar.json"))
    if not isinstance(calendar, list) or calendar != sorted({scan._day(d) for d in calendar}) or not 1 <= count <= 20:
        raise ValueError("交易日历或候选数量无效")
    mode = phase(now)
    if not calendar or day < calendar[0] or day > calendar[-1]:
        raise ValueError("交易日历未覆盖当前日期")
    if day not in calendar or not mode:
        return {"session": day, "phase": "休市", "candidates": [], "alerts": []}
    idx = calendar.index(day)
    if not idx:
        raise ValueError("缺少前一交易日")
    end = day if mode == "post" else calendar[idx - 1]
    key = (root, day, end, count, tracking)
    if cache is not None and key in cache:
        result = cache[key]
    else:
        cutoff = now if mode == "post" else min(now, datetime.fromisoformat(day + "T09:30:00+08:00"))
        try:
            marks = {}
            result = shortlist(root, calendar, end, cutoff, count, marks)
        except (ValueError, TypeError, KeyError, OSError):
            if mode != "live":
                raise
            result = {"reason": "日线不可用，仅监控持仓", "candidates": []}

        if (
            tracking is not None
            and mode in ("pre", "post")
            and result["coverage"]["coverage"] >= 0.95
            and result["coverage"]["feature_coverage"] >= 0.8
        ):
            from .cn_tracking import track

            frozen = {**result, "session": day, "phase": LABELS[mode], "checked": now.isoformat(timespec="seconds")}
            result["tracking"] = track(tracking, calendar, frozen, marks, count)
        if (
            cache is not None
            and "coverage" in result
            and result["coverage"]["feature_coverage"] >= 0.8
            and result["coverage"]["coverage"] >= 0.95
        ):
            cache.clear()
            cache[key] = result
    alerts = []
    if mode == "live":
        try:
            alerts = warnings(root, day, now, result["candidates"], result.get("held", []))
        except (ValueError, TypeError, KeyError, OSError):
            alerts = [{"symbol": "全部", "reason": "盘中行情不可用，请检查数据源"}]
    return {
        **result,
        "session": day,
        "phase": LABELS[mode],
        "alerts": alerts,
        "checked": now.isoformat(timespec="seconds"),
    }


def save(result, out):
    prefix = result["session"] + "-" + result["phase"]
    path = out / (prefix + ".json")
    if result["phase"] != "盘中" and path.exists():
        prior = json.loads(read(path))["coverage"]
        if prior["feature_coverage"] >= 0.8 and prior["coverage"] >= 0.95:
            return
    from tempfile import NamedTemporaryFile

    with NamedTemporaryFile(dir=out, delete=False) as f:
        f.write(encoded(result))
    Path(f.name).replace(path)
    for alert in result["alerts"]:
        marker = out / (prefix + "-" + alert["symbol"] + "-" + digest(alert["reason"].encode())[:10] + ".json")
        try:
            with marker.open("xb") as file:
                file.write(encoded(alert))
        except FileExistsError:
            continue
        print("预警", alert, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cache = {}
    while True:
        try:
            result = run(args.folder, count=args.count, cache=cache, tracking=args.out)
            phase_name = result["phase"]
            if phase_name != "休市":
                save(result, args.out)
            if not args.watch:
                print(json.dumps(result, ensure_ascii=False))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            if not args.watch:
                raise
            print("数据异常，等待更新", exc, flush=True)
        if not args.watch:
            break
        time.sleep(15)


if __name__ == "__main__":
    main()
