"""Independent end-of-day sources. No redirects, executable quote payloads or inferred session dates."""

import json
import os
import re
import time
from datetime import datetime
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .automatic_market import CANDIDATES
from .live_data import _NoRedirect, _unique_pairs

ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    ArithmeticError,
    HTTPException,
    ImportError,
    RuntimeError,
)
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
CODE = re.compile(r"(?:60[0-9]|68[89]|00[0-9]|30[01])[0-9]{3}")
SIX = tuple(k[:6] for k in CANDIDATES)


_cooldown = {}


def request(url, body=None):
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname
    if time.monotonic() < _cooldown.get(host, 0):
        raise OSError("行情源冷却中")
    try:
        return _read(url, body)
    except HTTPError as exc:
        seconds = {403: 3600, 429: 120}.get(exc.code, 60)
        retry = exc.headers.get("Retry-After", "") if exc.headers else ""
        if retry.isdigit() and retry.isascii() and len(retry) <= 6:
            seconds = max(seconds, int(retry))
        _cooldown[host] = time.monotonic() + seconds
        raise


def _read(url, body=None):
    headers = {"User-Agent": "EvoQuant-Research/1"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    with build_opener(_NoRedirect()).open(Request(url, body, headers), timeout=8) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("行情地址异常")
        raw = response.read(4_000_001)
    if not raw or len(raw) > 4_000_000:
        raise ValueError("行情包异常")
    return raw


def parse(raw):
    return json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_pairs)


def exchange(code):
    if not CODE.fullmatch(code):
        raise ValueError("无效证券代码")
    return ("sh" if code.startswith("6") else "sz") + code


def positive(text, scale=1):
    text = str(text)
    if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,8})?", text):
        raise ValueError("异常行情数值")
    value = Decimal(text) * scale
    if not 0 < value < 10**14 or value != int(value):
        raise ValueError("异常行情精度")
    return int(value)


def row(opening, close, prev, amount, name):
    prices = [positive(x, 100) for x in (opening, close, prev)]
    if max(prices) > 10**7 or not isinstance(name, str) or not 1 <= len(name.strip()) <= 32:
        raise ValueError("报价或证券名称异常")
    return [*prices, positive(amount), name.strip()]


def quotes(now, codes, provider, *, display=False):
    names = {exchange(c): c for c in codes}
    prefix = {"腾讯财经": "https://qt.gtimg.cn/q=", "新浪财经": "https://hq.sinajs.cn/list="}[provider]
    raw = request(prefix + ",".join(names)).decode("gb18030")
    found = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'(?:v_|var hq_str_)((?:sh|sz)[0-9]{6})="([^"]*)";', line.strip())
        if not match or match[1] not in names or match[1] in found:
            raise ValueError("证券代码不匹配")
        code = names[match[1]]
        found[match[1]] = None
        if not match[2]:
            continue
        if provider == "腾讯财经":
            a = match[2].split("~")
            if a[2] != code:
                raise ValueError("证券代码不匹配")
            if not a[30] or a[5] in ("", "0", "0.00") or a[6] in ("", "0"):
                continue
            stamp = datetime.strptime(a[30], "%Y%m%d%H%M%S")
            values = (a[5], a[3], a[4], positive(a[37], 10000), a[1])
        else:
            a = match[2].split(",")
            if a[1] in ("", "0", "0.000") or a[8] in ("", "0"):
                continue
            stamp = datetime.strptime(a[30] + " " + a[31], "%Y-%m-%d %H:%M:%S")
            values = (a[1], a[3], a[2], positive(a[9].split(".")[0]), a[0])
        if stamp.date() == now.date() and (display or stamp.hour >= 15) and stamp <= now.replace(tzinfo=None):
            record = row(*values)
            if display:
                found[match[1]] = {
                    "provider": provider,
                    "currency": "CNY",
                    "price": f"{record[1] / 100:.2f}",
                    "stamp": int(stamp.replace(tzinfo=now.tzinfo).timestamp()),
                }
            else:
                found[match[1]] = record
    return {names[k]: v for k, v in found.items() if v}


def display_quote(feed, symbol):
    """Fail over the visible price only; never issue a history token for a spot quote."""
    from .fund_daily import CN

    primary = feed.poll(symbol)
    if not isinstance(symbol, str) or not re.fullmatch(r"(?:6[0-9]{5}\.SS|[03][0-9]{5}\.SZ)", symbol):
        return {**primary, "provider": "雅虎财经"}
    now = datetime.now(CN)
    if now.timestamp() - primary.get("stamp", 0) <= 120:
        return {**primary, "provider": "雅虎财经"}
    for provider in ("腾讯财经", "新浪财经"):
        try:
            alt = quotes(now, [symbol[:6]], provider, display=True).get(symbol[:6])
            if alt and alt["stamp"] > primary.get("stamp", 0):
                return {**alt, "through": primary.get("through")}
        except ERRORS:
            continue
    return {**primary, "provider": "雅虎财经"}


def roster():
    count = int(parse(request(SINA + "getHQNodeStockCount?node=hs_a")))
    if not 3000 <= count <= 8000:
        raise ValueError("名单规模异常")
    seen = set()
    for offset in range(0, count, 80):
        query = urlencode({"page": 1 + offset // 80, "num": 80, "sort": "symbol", "asc": 1, "node": "hs_a"})
        batch = parse(request(SINA + "getHQNodeData?" + query))
        if len(batch) != min(80, count - offset):
            raise ValueError("名单分页不完整")
        for item in batch:
            code = item["code"]
            if code in seen or not re.fullmatch(r"[0-9]{6}", code):
                raise ValueError("名单重复")
            seen.add(code)
        time.sleep(0.35)
    return sorted(c for c in seen if CODE.fullmatch(c))


def ak_roster():
    # Optional dependency, only used for security identifiers, never a date or price.
    import akshare

    codes = akshare.stock_info_a_code_name()["code"].tolist()
    return sorted(c for c in codes if CODE.fullmatch(c))


def complete(rows, total):
    if not 3000 <= total <= 8000 or not total * 0.90 <= len(rows) <= total:
        raise ValueError("收盘覆盖率不足")
    return {"total": total, "rows": rows}


def batch(now, universe, provider):
    if not 3000 <= len(universe) <= 8000 or len(set(universe)) != len(universe):
        raise ValueError("证券名单不完整")
    rows = {}
    for i in range(0, len(universe), 80):
        rows.update(quotes(now, universe[i : i + 80], provider))
        if not rows or i + 80 - len(rows) > len(universe) * 0.1 + 80:
            raise ValueError("无有效收盘行情")
        time.sleep(0.35)
    return complete(rows, len(universe))


def tushare(now, token, *, roster_out=None):
    def table(api, params, fields):
        body = json.dumps({"api_name": api, "token": token, "params": params, "fields": ",".join(fields)}).encode()
        result = parse(request("https://api.tushare.pro", body))
        if result["code"] != 0 or result["data"]["fields"] != fields:
            raise ValueError("授权行情不可用")
        return result["data"]["items"]

    names = {}
    for symbol, name in table("stock_basic", {"list_status": "L"}, ["ts_code", "name"]):
        if CODE.fullmatch(symbol[:6]) and symbol[6:] in (".SH", ".SZ"):
            if symbol[6:] != (".SH" if symbol.startswith("6") else ".SZ"):
                raise ValueError("证券市场不匹配")
            if symbol in names:
                raise ValueError("名单重复")
            names[symbol] = name
    codes = sorted(symbol[:6] for symbol in names)
    if not 3000 <= len(codes) <= 8000:
        raise ValueError("授权名单不完整")
    if roster_out is not None:
        roster_out.extend(codes)
    date = now.strftime("%Y%m%d")
    rows = {}
    for symbol, day, opening, close, prev, amount in table(
        "daily", {"trade_date": date}, ["ts_code", "trade_date", "open", "close", "pre_close", "amount"]
    ):
        if symbol not in names:
            continue
        if day != date or symbol[:6] in rows:
            raise ValueError("日期或代码冲突")
        rows[symbol[:6]] = row(opening, close, prev, positive(amount, 1000), names[symbol])
    return {**complete(rows, len(names)), "roster": codes}


def select(now, primary, *, fixed=False, reference=None, priority=(), cached_roster=None):
    health = []

    def probe(name, loader, *, partial=False):
        try:
            data = loader()
            if not partial:
                if not data:
                    raise ValueError
                health.append([name, "可用"])
            return data
        except ERRORS as exc:
            reason = "请求失败" if isinstance(exc, (OSError, HTTPException)) else "数据未通过校验"
            if isinstance(exc, TimeoutError):
                reason = "请求超时"
            elif isinstance(exc, ConnectionError):
                reason = "连接异常"
            if isinstance(exc, HTTPError):
                reason = "服务返回 " + str(exc.code)
            health.append([name, reason])
            return None

    source = "雅虎财经" if fixed else "东方财富"
    data = probe(source, primary)
    token = os.getenv("EVO_TUSHARE_TOKEN", "").strip()
    authorized_codes = []
    if not fixed and not data and token:
        source = "授权日线"
        data = probe(source, lambda: tushare(now, token, roster_out=authorized_codes))
    if not fixed and not data:
        if authorized_codes:
            universe = authorized_codes
            health.append(["授权名单", "可用，仅使用证券代码"])
        else:
            universe = probe("新浪名单", roster)
        if not universe and os.getenv("EVO_AKSHARE_ROSTER") == "1":
            universe = probe("扩展名单", ak_roster)
        cached = False
        if not universe and cached_roster is not None:
            universe = probe("近期缓存名单", cached_roster)
            cached = True
        if universe:
            for provider in ("腾讯财经", "新浪财经"):
                source = provider
                data = probe(provider, lambda p=provider: batch(now, universe, p))
                if data:
                    if not cached:
                        data["roster"] = sorted(universe)
                    break
    verified = set()
    conflicts = {}
    if data or fixed:
        providers = ["腾讯财经", "新浪财经"]
        if not fixed and reference is not None:
            providers.insert(0, "雅虎财经")
        if not fixed and token and source == "东方财富":
            providers.insert(1 if reference is not None else 0, "授权日线")
        for provider in providers:
            if provider == source or any(h[0] == provider for h in health):
                continue
            if provider == "雅虎财经":
                check = probe(provider, lambda: reference()["rows"])
            elif provider == "授权日线":
                check = probe(provider, lambda: tushare(now, token)["rows"])
            elif fixed:
                check = probe(provider, lambda p=provider: quotes(now, SIX, p))
            else:
                # Keep evidence from completed batches even if a later request fails.
                pending = data["rows"].keys() - verified
                first = set(priority) | set(SIX)
                codes = sorted(pending & first) + sorted(pending - first)
                check = {}
                deadline = time.monotonic() + 90
                for i in range(0, len(codes), 80):
                    if time.monotonic() >= deadline:
                        health.append([provider, "核对超时，保留已核对结果"])
                        break
                    group = codes[i : i + 80]
                    chunk = probe(provider, lambda p=provider, g=group: quotes(now, g, p), partial=True)
                    if chunk is None:
                        break
                    check.update({c: chunk[c] for c in group if c in chunk})
                    if i + 80 < len(codes):
                        time.sleep(0.35)
                health.append([provider, f"取得可比报价 {len(check)} 只"])
            if not check:
                continue
            if not data:
                if set(check) == set(SIX):
                    source = provider
                    data = {"total": len(SIX), "rows": check}
                continue
            common = check.keys() & data["rows"].keys()
            matches = set()
            for code in sorted(common):
                if check[code][:2] == data["rows"][code][:2]:
                    matches.add(code)
                    continue
                for index, label in enumerate(("开盘", "收盘")):
                    original, other = data["rows"][code][index], check[code][index]
                    if original != other:
                        conflicts.setdefault(code, []).append(
                            f"{code} {label} {source} {original / 100:.2f}、{provider} {other / 100:.2f}"
                        )
            verified.update(matches)
            if matches:
                health.append([provider, f"核对一致 {len(matches)} 只"])
            if not conflicts and data["rows"].keys() <= verified:
                break
    if conflicts:
        details = "；".join(text for items in list(conflicts.values())[:6] for text in items)
        if len(conflicts) > 6:
            details += f"等共 {len(conflicts)} 只"
        health.append(["价格冲突", details + "，冲突未入账"])
        if fixed:
            return None, health
        remaining = {k: v for k, v in data["rows"].items() if k not in conflicts}
        if len(remaining) < data["total"] * 0.9:
            health.append(["覆盖不足", "隔离异常后不足九成，暂停入账"])
            return None, health
        data = {**data, "rows": remaining, "quarantined": sorted(conflicts)}
        health.append(["已隔离", f"{len(conflicts)} 只，本期不参与筛选和成交"])
    if data:
        checked = sorted(verified - conflicts.keys())
        health.append(["交叉核验", f"一致 {len(checked)} 只，未核验 {len(data['rows']) - len(checked)} 只"])
        data.update(provider=source, cross_checked=len(checked), verified_codes=checked, health=health)
    return data, health
