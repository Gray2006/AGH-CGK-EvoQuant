"""Read-only desktop quotes and frozen, completed daily bars."""

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .data import number, parse
from .live_data import _NoRedirect, _unique_pairs

LIMIT = 2_000_000


def fetch(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=2y"
    req = Request(url, headers={"User-Agent": "EvoQuant-Research/1", "Accept": "application/json"})
    with build_opener(_NoRedirect()).open(req, timeout=8) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError
        return response.read(LIMIT + 1)


def price(value):
    if type(value) not in (int, Decimal) or not 0 < value <= 10**12:
        raise ValueError
    result = format(value, ".8f").rstrip("0").rstrip(".")
    if number(result, name="price") <= 0:
        raise ValueError
    return result


def decode(raw, symbol, now):
    if len(raw) > LIMIT:
        raise ValueError
    chart = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_pairs)["chart"]
    (item,) = chart["result"]
    meta = item["meta"]
    stamp = meta["regularMarketTime"]
    if (
        chart["error"]
        or meta["symbol"] != symbol
        or meta["dataGranularity"] != "1d"
        or type(stamp) is not int
        or not 0 < stamp <= now
        or not re.fullmatch("[A-Z]{3}", meta["currency"])
    ):
        raise ValueError
    quote = {"price": price(meta["regularMarketPrice"]), "currency": meta["currency"], "stamp": stamp}
    zone = timezone(timedelta(seconds=meta["gmtoffset"]))
    cutoff = datetime.fromtimestamp(now, zone).date()
    lines = ["date,open,close,volume,tradable"]
    observed = datetime.fromtimestamp(stamp, zone)
    (bars,) = item["indicators"]["quote"]
    for ts, opening, close, volume in zip(item["timestamp"], bars["open"], bars["close"], bars["volume"], strict=True):
        if type(ts) is not int or ts > now:
            raise ValueError
        day = datetime.fromtimestamp(ts, zone).date()
        if day >= cutoff:
            # Only expose a same-day close to the separate prospective CN
            # account when the daily bar and the session quote agree.
            if (
                re.fullmatch(r"(?:(?:60[0-9]|68[89])[0-9]{3}\.SS|(?:00[0-9]|30[01])[0-9]{3}\.SZ)", symbol)
                and meta["gmtoffset"] == 28800
                and quote["currency"] == "CNY"
                and observed.date() == day == cutoff
                and observed.hour >= 15
                and type(volume) is int
                and 0 < volume <= 10**12
                and opening
                and close
                and round(Decimal(price(close)), 2) == round(Decimal(quote["price"]), 2)
            ):
                if "session" in quote:
                    raise ValueError("duplicate closing bar")
                quote["session"] = {
                    "day": day.isoformat(),
                    "open": price(opening),
                    "close": price(close),
                    "volume": volume,
                }
            continue
        if type(volume) is not int or not 0 < volume <= 10**12 or opening is None or close is None:
            return quote, None
        lines.append(f"{day},{price(opening)},{price(close)},{volume},1")
    if len(lines) < 3:
        return quote, None
    snapshot = parse(("\n".join(lines) + "\n").encode())
    if (cutoff - snapshot.bars[-1].day).days > 10:
        return quote, None
    if "session" in quote:
        quote["session"]["previous"] = str(snapshot.bars[-1].close)
    return quote, snapshot


class DesktopMarket:
    def __init__(self, tools):
        self.tools = tools
        self.lock = threading.Lock()
        self.cache = {}
        self.resume = 0
        # Windows TEMP may use an 8.3 alias. Resolve the owned directory once,
        # leaving the picker and file-level symlink checks intact.
        self.directory = TemporaryDirectory(prefix="evomarket-")
        self.root = Path(self.directory.name).resolve(strict=True)

    def poll(self, symbol):
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}(?:=X)?", symbol):
            return {"error": "请输入有效证券代码"}
        with self.lock:
            now = time.monotonic()
            if now < self.resume:
                return {"error": "行情源限制访问，稍后自动重试"}
            until, previous = self.cache.get(symbol, (0, {}))
            if now < until:
                return previous
            stage = "行情获取"
            try:
                raw = fetch(symbol)
                stage = "报价校验"
                quote, snapshot = decode(raw, symbol, time.time())
                if snapshot:
                    stage = "日线缓存"
                    path = self.root / f"{symbol}-{snapshot.sha256}.csv"
                    if path.is_symlink():
                        raise ValueError("unsafe market cache")
                    if not path.exists():
                        path.write_bytes(snapshot.raw)
                    if path.read_bytes() != snapshot.raw:
                        raise ValueError
                    stage = "日线登记"
                    token = self.tools._register_selection("preview", "csv", path)["token"]
                    quote.update(token=token, through=str(snapshot.bars[-1].day))
            except HTTPError as exc:
                delay = {403: 3600, 429: 120}.get(exc.code, 60)
                retry = exc.headers.get("Retry-After", "") if exc.headers else ""
                self.resume = time.monotonic() + max(delay, int(retry) if re.fullmatch(r"\d{1,6}", retry) else 0)
                return {"error": "行情源暂不可用，稍后自动重试"}
            except (OSError, ValueError, KeyError, TypeError, OverflowError, ArithmeticError) as exc:
                quote = {"error": stage + "失败，稍后自动重试", "error_type": type(exc).__name__}
            if len(self.cache) >= 64 and symbol not in self.cache:
                self.cache.pop(next(iter(self.cache)))
            self.cache[symbol] = (time.monotonic() + 60, quote)
            return quote


# Fixed before replay. Do not select today's winners and backfill their returns.
CANDIDATES = {
    "600519.SS": "贵州茅台",
    "000001.SZ": "平安银行",
    "600900.SS": "长江电力",
    "000333.SZ": "美的集团",
    "600036.SS": "招商银行",
    "002594.SZ": "比亚迪",
}
PREFERENCES = {
    "稳健": {"保守": 75, "均衡": 25},
    "均衡": {"保守": 30, "均衡": 50, "积极": 20},
    "进取": {"均衡": 30, "积极": 70},
    "动态": {"动态择时": 100},
}
WINDOWS = {"保守": 60, "均衡": 20, "积极": 10, "动态择时": 20}


def allocation(feed, symbols, cash, tier, *, preference=None):
    """Recompute a rolling simulation without advancing the user's durable ledger."""
    from dataclasses import asdict

    from .engine import Config
    from .managed import advance
    from .portfolio import DSL_SCHEMA, ROTATION, SCHEMA
    from .protection import TIERS
    from .report import digest, encoded

    if preference is not None:
        if not isinstance(preference, str) or preference not in PREFERENCES:
            raise ValueError("请选择有效的风险偏好")
        symbols, cash, tier = list(CANDIDATES), "100000", PREFERENCES[preference]
    if (
        type(symbols) is not list
        or not 2 <= len(symbols) <= (len(CANDIDATES) if preference else 4)
        or any(not isinstance(s, str) or not re.fullmatch("[A-Z0-9][A-Z0-9.-]{0,14}", s) for s in symbols)
        or len(set(symbols)) != len(symbols)
        or not isinstance(tier, (str, dict))
        or not isinstance(cash, str)
        or not re.fullmatch("[1-9][0-9]{2,8}", cash)
    ):
        raise ValueError("请填写二至四个不同标的和三至九位整数模拟本金")
    weights = tier if isinstance(tier, dict) else {tier: 100}
    if (
        not weights
        or any(k not in TIERS or type(v) is not int or not 0 <= v <= 100 for k, v in weights.items())
        or sum(weights.values()) != 100
    ):
        raise ValueError("风险产品比例须为整数，合计百分之百")
    entries = []
    quotes = {}
    currency = None
    days = None
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for i, symbol in enumerate(symbols):
            q = feed.poll(symbol)
            if not q.get("token"):
                raise ValueError(symbol + " · " + q.get("error", "无可用日线"))
            if preference and q["currency"] != "CNY":
                raise ValueError("候选池币种不符，已暂停模拟")
            if currency and currency != q["currency"]:
                raise ValueError("组合标的必须使用相同币种")
            currency = q["currency"]
            with feed.tools._guard:
                path = feed.tools._selected[q["token"]][2]
            snapshot = parse(path.read_bytes())
            if snapshot.sha256 != path.stem.split("-")[-1]:
                raise ValueError("缓存已改变，请重新获取行情")
            bars = snapshot.bars[-240:]
            if preference and len(bars) < 66:
                raise ValueError("日线不足六十六个交易日，暂停自动筛选")
            dates = [b.day for b in bars]
            if len(bars) < 21 or (days and dates != days):
                raise ValueError("至少需要二十一个交易日，且组合交易日必须一致")
            days = dates
            lines = ["date,open,close,volume,tradable"]
            for b in bars:
                lines.append(f"{b.day},{b.open:.2f},{b.close:.2f},{b.volume},1")
            raw = ("\n".join(lines) + "\n").encode()
            name = f"asset-{i}.csv"
            (root / name).write_bytes(raw)
            key = symbol.split(".")[0] if preference else symbol.replace(".", "_")
            quotes[key] = {"symbol": symbol, "price": q["price"], "stamp": q["stamp"]}
            entries.append(
                {
                    "symbol": key,
                    "csv": name,
                    "sha256": digest(raw),
                    "weight": "0.15" if preference else {2: "0.4", 3: "0.3", 4: "0.225"}[len(symbols)],
                    "strategies": [
                        {
                            "weight": "1",
                            "spec": {"schema": DSL_SCHEMA, "expression": "close > sma(10)", "parameters": {}},
                        }
                    ],
                }
            )
        manifest = root / "manifest.json"
        products = []
        for name, weight in weights.items():
            if not weight:
                continue
            principal = Decimal(cash) * weight / 100
            lookback = WINDOWS[name] if preference else 20
            if preference:
                for asset in entries:
                    asset["strategies"][0]["spec"]["expression"] = f"close > sma({lookback})"
            manifest.write_bytes(
                encoded(
                    {
                        "schema": SCHEMA,
                        "currency": currency,
                        "config": asdict(Config(initial_cash=format(principal, "f"), max_allocation="0.9")),
                        "max_asset_weight": "0.4",
                        "rebalance_every": 5,
                        "risk_lookback": lookback,
                        "allocation_mode": ROTATION if preference else "greedy_min_variance",
                        "assets": entries,
                    }
                )
            )
            result = advance(manifest, root / f"{len(products)}.sqlite", name, len(days), include_nav=True)
            nav = result.pop("nav_minor")
            last = result["last"]
            estimate = Decimal(last["cash_minor"]) / 100 + sum(
                Decimal(q["price"]) * last["positions"][key] for key, q in quotes.items()
            )
            products.append(
                {
                    "name": name,
                    "weight": weight,
                    "lookback": lookback,
                    "principal_minor": int(principal * 100),
                    "estimate_minor": round(estimate * 100),
                    "nav_minor": nav,
                    "report": result,
                }
            )
        total = sum(p["estimate_minor"] for p in products)
        return {
            "ok": True,
            "quotes": quotes,
            "estimate": f"{Decimal(total) / 100:.2f}",
            "preference": preference,
            "candidates": CANDIDATES if preference else {},
            "products": products,
            "start": str(days[0]),
            "report": products[0]["report"],
            "execution_enabled": False,
        }
