"""VPS-only OKX spot / isolated net strategy. No desktop credentials."""

import base64
import hmac
import itertools
import json
import os
import sqlite3
import time
from datetime import UTC, datetime
from decimal import ROUND_DOWN
from decimal import Decimal as D
from http.client import HTTPSConnection
from urllib.parse import urlencode
from uuid import uuid4

from .strategy_pool import PROFILES, pool, stress_leverage

INSTRUMENTS = ("BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP")


def check(ok, message):
    if not ok:
        raise ValueError(message)


class OKX:
    def __init__(self, mode):
        check(mode == "demo", "本版本仅支持模拟盘")
        self.mode = mode
        prefix = "EVO_OKX_" + mode.upper() + "_"
        self.key, self.secret, self.passphrase = (os.environ[prefix + k] for k in ("KEY", "SECRET", "PASSPHRASE"))

    def call(self, path, params=None, *, body=None):
        check(self.mode == "demo", "本版本仅支持模拟盘")
        target = "/api/v5/" + path + ("?" + urlencode(params) if params else "")
        method = "GET" if body is None else "POST"
        payload = "" if body is None else json.dumps(body, separators=(",", ":"))
        headers = {"Content-Type": "application/json", "x-simulated-trading": "1"}
        if not path.startswith(("market/", "public/")):
            stamp = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            msg = (stamp + method + target + payload).encode()
            signature = base64.b64encode(hmac.digest(self.secret.encode(), msg, "sha256")).decode()
            headers.update(
                {
                    "OK-ACCESS-KEY": self.key,
                    "OK-ACCESS-SIGN": signature,
                    "OK-ACCESS-TIMESTAMP": stamp,
                    "OK-ACCESS-PASSPHRASE": self.passphrase,
                }
            )
        con = HTTPSConnection("www.okx.com", timeout=6)
        try:
            con.request(method, target, payload.encode(), headers)
            response = con.getresponse()
            check(response.status == 200, "交易所 HTTP 错误")
            data = json.loads(response.read(1024 * 1024))
            check(data["code"] == "0" and isinstance(data["data"], list), "交易所未确认")
            return data["data"]
        finally:
            con.close()


def trend(candles, now):
    bars = sorted((int(x[0]), D(x[4])) for x in candles if x[8] == "1")[-21:]
    check(len(bars) == 21 and 3600000 <= now - bars[-1][0] < 7200000, "小时线不足或过期")
    check(all(b[0] - a[0] == 3600000 for a, b in itertools.pairwise(bars)), "小时线断档")
    prices = [v for _, v in bars]
    check(min(prices) > 0, "收盘价无效")
    fast = sum(prices[-5:]) / 5
    slow = sum(prices[-20:]) / 20
    vol = (sum((b / a - 1) ** 2 for a, b in itertools.pairwise(prices)) / 20).sqrt()
    long = prices[-1] > fast > slow and vol < D("0.025")
    level = 3 if vol < D(".004") else 2 if vol < D(".01") else 1
    short = prices[-1] < fast < slow and vol < D("0.025")
    return bars[-1][0], long, short, level, prices


def signal(candles, now, max_leverage):
    bar, long, _, level, _ = trend(candles, now)
    return bar, long, min(level, max_leverage) if long else 1


class Strategy:
    def __init__(
        self,
        api,
        db_path,
        instrument,
        amount,
        budget,
        leverage=1,
        *,
        shorts=False,
        native_stop=False,
        fee_budget=None,
        reserve_pct="20",
        allocation_pct="25",
        slippage_bps="2",
        min_net_bps="5",
        pool_profile=None,
    ):
        check(
            instrument in INSTRUMENTS and (leverage == "auto" or (type(leverage) is int and leverage >= 1)),
            "品种或杠杆不支持",
        )
        check(api.mode == "demo", "本版本仅支持模拟盘")
        self.api, self.inst, self.amount, self.budget = api, instrument, D(amount), D(budget)
        check(0 < self.amount <= self.budget and self.budget.is_finite(), "需要正数开仓额度")
        self.swap = instrument.endswith("-SWAP")
        check(pool_profile is None or pool_profile in PROFILES, "未知资金池档案")
        self.pool_profile = pool_profile
        self.leverage = leverage if self.swap else 1
        check(not (shorts or native_stop) or (self.swap and api.mode == "demo"), "双向与附带止损仅开放模拟永续")
        self.shorts, self.native_stop = shorts, native_stop
        self.fee_budget = D(fee_budget) if fee_budget is not None else None
        check(self.fee_budget is None or (self.fee_budget.is_finite() and self.fee_budget > 0), "手续费预算无效")
        self.reserve, self.allocation, self.slip, self.hurdle = map(
            D, (reserve_pct, allocation_pct, slippage_bps, min_net_bps)
        )
        check(
            all(x.is_finite() for x in (self.reserve, self.allocation, self.slip, self.hurdle))
            and 0 <= self.reserve <= 100
            and 0 < self.allocation <= 100
            and 0 <= self.slip <= 10000
            and 0 <= self.hurdle <= 10000,
            "资金比例或成本参数无效",
        )
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
        self.db.execute("BEGIN EXCLUSIVE")
        self.db.execute("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,at INTEGER,event TEXT,payload TEXT)")
        self.db.commit()
        row = self.db.execute("SELECT payload FROM state WHERE id=1").fetchone()
        self.state = (
            json.loads(row[0])
            if row
            else {"qty": "0", "basis": "0", "used": "0", "bar": 0, "pending": None, "locked": False}
        )
        self.info = {}
        self.profile = {
            "mode": api.mode,
            "instrument": instrument,
            "amount": str(self.amount),
            "budget": str(self.budget),
            "max_leverage": self.leverage,
            **({"pool_profile": self.pool_profile} if self.pool_profile else {}),
            "capital": dict(
                zip(
                    ("reserve_pct", "allocation_pct", "slippage_bps", "min_net_bps"),
                    map(str, (self.reserve, self.allocation, self.slip, self.hurdle)),
                    strict=True,
                )
            ),
            **({"fee_budget": str(self.fee_budget)} if self.fee_budget else {}),
            **({"shorts": True} if shorts else {}),
            **({"native_stop": True} if native_stop else {}),
        }

    def save(self, event):
        raw = json.dumps(self.state, allow_nan=False)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES(1,?)", (raw,))
            self.db.execute("INSERT INTO events(at,event,payload) VALUES(?,?,?)", (int(time.time()), event, raw))

    def reconcile(self):
        s = self.state
        if not s["pending"]:
            return
        order = self.api.call("trade/order", {"instId": self.inst, "clOrdId": s["pending"]})[0]
        check(
            order["clOrdId"] == s["pending"]
            and order["instId"] == self.inst
            and order["side"] == s["side"]
            and order["state"] in ("filled", "canceled"),
            "委托待核对",
        )
        size = D(order["accFillSz"])
        check(0 <= size <= D(s["size"]), "成交量异常")
        if size:
            currency, fee = order["feeCcy"], D(order["fee"])
            avg = D(order["avgPx"])
            check(fee.is_finite() and currency and avg.is_finite() and avg > 0, "费用或均价异常")
            costs = s.get("fees", {}).copy()
            costs[currency] = format(D(costs.get(currency, "0")) - fee, "f")
            multiplier = D(1) if currency == "USDT" else avg if currency == self.inst.split("-")[0] else None
            spent = D(s.get("fee_spent", "0")) + max(-fee, D(0)) * (multiplier or 0)
            if not D(s["qty"]):
                if not self.swap and order["feeCcy"] == self.inst.split("-")[0]:
                    size += D(order["fee"])
                check(size > 0 and D(order["avgPx"]) > 0, "成交回报异常")
                check(s["side"] == "buy" or self.shorts, "禁止开空")
                s.update(qty=str(size if s["side"] == "buy" else -size), basis=order["avgPx"], best=order["avgPx"])
            else:
                held = D(s["qty"])
                check(size <= abs(held) and (held > 0) == (s["side"] == "sell"), "减仓异常")
                s["qty"] = str(held - size if held > 0 else held + size)
            s.update(fees=costs, fee_spent=format(spent, "f"))
            if multiplier is None and fee:
                s["unknown_fee"] = True
        s["last_order"] = {k: order.get(k) for k in ("ordId", "side", "state", "avgPx", "accFillSz", "fee", "feeCcy")}
        s["pending"] = None
        self.save("reconciled")

    def snapshot(self):
        check(self.api.mode == "demo", "本版本仅支持模拟盘")
        call = self.api.call
        s = self.state
        cfg = call("account/config")[0]
        uid = cfg["uid"]
        check(
            uid and cfg["posMode"] == "net_mode" and "withdraw" not in cfg["perm"].split(","),
            "需要无提现权限的单向账户",
        )
        binding = {**self.profile, "uid": uid}
        if "binding" in s and "capital" not in s["binding"]:
            legacy = {k: v for k, v in binding.items() if k != "capital"}
            check(
                s["binding"] == legacy and (self.reserve, self.allocation, self.slip, self.hurdle) == (20, 25, 2, 5),
                "旧账本必须使用默认资金配置",
            )
            s["binding"] = binding
            self.save("capital_defaults")
        if "binding" not in s:
            s["binding"] = binding
            self.save("bound")
        check(s["binding"] == binding, "账户或配置已变")
        self.reconcile()
        positions = call("account/positions")
        check(not call("trade/orders-pending"), "存在活动委托")
        coin = self.inst.split("-")[0]
        balance = call("account/balance", {"ccy": "USDT," + coin})[0]
        details = {x["ccy"]: x for x in balance["details"]}
        usdt = D(details["USDT"]["availBal"])
        qty = D(details.get(coin, {}).get("cashBal", "0"))
        if self.swap:
            qty = D(0)
        actual_leverage = None if self.swap else "1"
        for pos in positions:
            if D(pos["pos"]):
                check(
                    self.swap
                    and pos["instId"] == self.inst
                    and pos["mgnMode"] == "isolated"
                    and pos["posSide"] == "net"
                    and 0
                    < D(pos["lever"])
                    <= (
                        s.get("allocation", {}).get("target_leverage", 0) if self.leverage == "auto" else self.leverage
                    ),
                    "存在非托管持仓",
                )
                actual_leverage = pos["lever"]
                qty = D(pos["pos"])
        check(qty == D(s["qty"]) and (qty >= 0 or self.shorts), "持仓不一致")
        equity = D(balance["totalEq"])
        check(equity.is_finite() and equity > 0, "账户权益异常")
        peak = D(s.get("peak", "0"))
        if equity > peak:
            peak = equity
            s["peak"] = str(peak)
            self.save("equity_peak")
        drawdown = 1 - equity / peak
        if drawdown >= D(".10") and not s["locked"]:
            s["locked"] = True
            self.save("drawdown_lock")
        self.info = {
            "fees": s.get("fees", {}),
            "fee_spent": s.get("fee_spent", "0"),
            "unknown_fee": s.get("unknown_fee", False),
            "drawdown": str(drawdown),
            "uid_tail": uid[-4:],
            "actual_leverage": actual_leverage,
            "available": str(usdt),
            "usdt_equity": details["USDT"]["eq"],
            "qty": str(qty),
            "used": s["used"],
            "last_order": s.get("last_order"),
            "locked": s["locked"],
            "can_trade": "trade" in cfg["perm"].split(","),
            "checked": int(time.time()),
        }
        return self.info

    def cycle(self):
        check(self.api.mode == "demo", "本版本仅支持模拟盘")
        info = self.snapshot()
        check(info["can_trade"], "缺少交易权限")
        call = self.api.call
        s = self.state
        params = {"instId": self.inst}
        spec = call("public/instruments", {**params, "instType": "SWAP" if self.swap else "SPOT"})[0]
        check(spec["instId"] == self.inst and spec["state"] == "live", "品种不可用")
        if self.swap:
            check(
                spec["ctType"] == "linear"
                and spec["ctValCcy"] == self.inst.split("-")[0]
                and spec["settleCcy"] == "USDT",
                "合约单位异常",
            )
        unit = D(spec["ctVal"]) if self.swap else D(1)
        lot = D(spec["lotSz"])
        check(unit > 0 and lot > 0 and D(spec["minSz"]) > 0, "交易单位无效")
        bars = call("market/candles", {**params, "bar": "1H", "limit": "120" if self.pool_profile else "24"})
        bar, long, short, band, prices = trend(bars, int(time.time() * 1000))
        direction = 1 if long else -1 if short and self.shorts else 0
        dd = D(info["drawdown"])
        cap = 1 if dd >= D(".05") else 2 if dd >= D(".03") else 3
        equity = D(info["usdt_equity"])
        available = D(info["available"])
        check(equity.is_finite() and available.is_finite(), "资金数据无效")
        reserve_pct = self.reserve
        weight = D(1)
        if self.pool_profile and not D(s["qty"]):
            active, floor, weights = pool(
                bars, bar, direction, self.shorts, self.pool_profile, dd, band, (10 + self.slip) / 10000
            )
            reserve_pct = max(floor, self.reserve)
            weight = min(D(1), sum(weights.values()))
            info.update(active_pool=active, pool_weights={k: str(v) for k, v in weights.items()})
        reserve = max(D(0), equity) * reserve_pct / 100
        free = max(D(0), min(equity, available) - reserve)
        tier = 1 if free < 2 * self.amount else 2 if free < 4 * self.amount else 3
        dynamic = self.leverage == "auto" or self.leverage > 3
        level = min(band, cap, tier, 3 if dynamic else self.leverage) if direction else 1
        if info.get("active_pool") == "conservative":
            level = min(level, 2)
        limit = min(
            self.amount * min(band, cap, tier) / 3,
            free / D("1.02"),
            max(D(0), equity) * self.allocation / 100,
            self.budget - D(s["used"]),
        )
        amount = max(D(0), limit * weight).quantize(D(".00000001"), rounding=ROUND_DOWN).normalize()
        info.update(
            reserved=format(reserve, "f"),
            deployable=format(free, "f"),
            entry_strategy={1: "突破确认", 2: "动量确认", 3: "均线趋势"}[tier],
        )
        info.update(
            signal={1: "long", -1: "short", 0: "cash"}[direction],
            target_leverage=level,
            entry_limit=format(amount, "f") if direction and not s["locked"] else "0",
        )
        qty = D(s["qty"])
        if qty:
            info.update(target_leverage=info["actual_leverage"], entry_limit="0")
        if qty and self.pool_profile:
            info.update({k: v for k, v in s.get("allocation", {}).items() if k in ("active_pool", "pool_weights")})
        if not qty:
            check(not s["locked"], "已触发止损锁定")
            if not direction or bar <= s["bar"]:
                return
            if not amount:
                info["entry_block"] = "无合格策略" if not weight else "可调资金或预算不足"
                return
            if tier == 1 and (prices[-1] <= max(prices[-11:-1]) if long else prices[-1] >= min(prices[-11:-1])):
                info["entry_block"] = "等待突破前十小时收盘区间"
                return
            if tier == 2 and any(direction * (a - b) <= 0 for a, b in zip(prices[-3:], prices[-4:-1], strict=True)):
                info["entry_block"] = "等待连续三小时同向"
                return
            check(not info["unknown_fee"], "手续费币种待核对")
            query = (
                {"instType": "SWAP", "instFamily": self.inst.removesuffix("-SWAP")}
                if self.swap
                else {"instType": "SPOT", **params}
            )
            fees = call("account/trade-fee", query)[0]
            rate = D(fees["takerU" if self.swap else "taker"])
            check(rate.is_finite() and abs(rate) < 1, "费率异常")
            estimated = max(-rate, D(0)) * amount * 2
            info.update(taker_rate=str(rate), round_trip_fee=format(estimated, "f"))
            if self.fee_budget and D(info["fee_spent"]) + estimated > self.fee_budget:
                info["fee_blocked"] = True
                return
            if self.native_stop:
                check(not call("trade/orders-algo-pending", {"ordType": "conditional"}), "存在未清理止损")
            if amount * D("1.01") + estimated > free:
                info["entry_block"] = "费用将占用预留资金"
                return
            funding = D(0)
            if self.swap:
                data = call("public/funding-rate", params)[0]
                now = int(time.time() * 1000)
                rate_paid = D(data["fundingRate"])
                check(
                    data["instId"] == self.inst
                    and 0 <= now - int(data["ts"]) <= 60000
                    and int(data["fundingTime"]) > now
                    and rate_paid.is_finite()
                    and abs(rate_paid) < 1,
                    "资金费率无效或过期",
                )
                funding = max(D(0), direction * rate_paid)
        quote = call("market/ticker", params)[0]
        check(quote["instId"] == self.inst and 0 <= int(time.time() * 1000) - int(quote["ts"]) <= 5000, "报价过期")
        bid, ask = D(quote["bidPx"]), D(quote["askPx"])
        check(0 < bid <= ask, "盘口异常")
        buy = qty < 0 if qty else direction > 0
        price = ask if buy else bid
        if qty:
            basis = D(s["basis"])
            best = D(s.get("best", s["basis"]))
            improved = max(best, price) if qty > 0 else min(best, price)
            if improved != best:
                s["best"] = str(improved)
                self.save("trailing_peak")
            if qty > 0:
                stop_px = improved * D(".99") if improved >= basis * D("1.02") else basis * D(".98")
                stop = price <= stop_px
            else:
                stop_px = improved * D("1.01") if improved <= basis * D(".98") else basis * D("1.02")
                stop = price >= stop_px
            info["exit_trigger"] = str(stop_px)
            if stop and not s["locked"]:
                s["locked"] = True
                self.save("exit_lock")
            if qty * direction > 0 and not s["locked"]:
                if self.native_stop:
                    pending = call("trade/orders-algo-pending", {"ordType": "conditional", **params})
                    check(
                        any(
                            a["instId"] == self.inst
                            and a["state"] == "live"
                            and a["algoClOrdId"] == s["stop_id"]
                            and D(a["sz"]) == abs(qty)
                            and a["side"] == ("sell" if qty > 0 else "buy")
                            and D(a["slTriggerPx"]) == D(s["stop_price"])
                            for a in pending
                        ),
                        "交易所止损未确认",
                    )
                    info["native_verified"] = True
                return
        else:
            spread = ask / bid - 1
            gross = direction * (prices[-1] / prices[-5] - 1) * 10000
            cost = (estimated / amount + funding + spread) * 10000 + 2 * self.slip
            net = gross - cost
            info.update(gross_bps=str(gross), cost_bps=str(cost), net_bps=str(net), funding_bps=str(funding * 10000))
            if spread > D(".002") or net <= self.hurdle:
                info["entry_block"] = "价差过大" if spread > D(".002") else "净动量不足"
                return
        size = abs(qty) if qty else amount / (unit * price)
        size = (size / lot).to_integral_value(rounding=ROUND_DOWN) * lot
        if not qty and size < D(spec["minSz"]):
            info["entry_block"] = "不足最小交易量"
            return
        check(size >= D(spec["minSz"]), "不足最小交易量")
        if not qty:
            if self.swap:
                if dynamic:
                    tiers = call(
                        "public/position-tiers",
                        {"instType": "SWAP", "tdMode": "isolated", "instFamily": self.inst.removesuffix("-SWAP")},
                    )
                    ceiling = stress_leverage(bars, bar, prices, tiers, size, free, self.amount, cost)
                    if self.leverage != "auto":
                        ceiling = min(ceiling, self.leverage)
                    if level == 3 and dd < D(".01") and spread <= D(".0005") and funding <= D(".0003"):
                        level = ceiling
                    else:
                        level = min(level, ceiling)
                    if info.get("active_pool") == "conservative":
                        level = min(level, 2)
                    info["target_leverage"] = level
                    if level < 1:
                        info["entry_block"] = "压力测试未通过"
                        return
                    check(0 <= int(time.time() * 1000) - int(quote["ts"]) <= 5000, "风险校验后报价过期")
                lev = {**params, "mgnMode": "isolated"}
                call("account/set-leverage", body={**lev, "lever": str(level)})
                actual = call("account/leverage-info", lev)[0]
                check(
                    actual["instId"] == self.inst and actual["mgnMode"] == "isolated" and D(actual["lever"]) == level,
                    "杠杆未确认",
                )
                check(0 <= int(time.time() * 1000) - int(quote["ts"]) <= 5000, "杠杆确认后报价过期")
            s["allocation"] = {
                key: info[key]
                for key in (
                    "entry_strategy",
                    "reserved",
                    "deployable",
                    "entry_limit",
                    "target_leverage",
                    "gross_bps",
                    "cost_bps",
                    "net_bps",
                    "funding_bps",
                )
            }
            if self.pool_profile:
                s["allocation"].update(active_pool=info["active_pool"], pool_weights=info["pool_weights"])
        side = "buy" if buy else "sell"
        order = {
            **params,
            "clOrdId": "EVO" + uuid4().hex[:28],
            "side": side,
            "ordType": "ioc",
            "tdMode": "isolated" if self.swap else "cash",
            "sz": format(size, "f"),
            "px": format(price, "f"),
        }
        if self.swap and qty:
            order["reduceOnly"] = True
        if not qty:
            if self.native_stop:
                tick = D(spec["tickSz"])
                check(tick > 0, "价格精度异常")
                offset = (price * D(".02") / tick).to_integral_value(rounding=ROUND_DOWN) * tick
                trigger = price - offset if buy else price + offset
                check(trigger < bid if buy else trigger > ask, "止损价无效")
                s.update(stop_id="SL" + uuid4().hex[:28], stop_price=format(trigger, "f"))
                order["attachAlgoOrds"] = [
                    {
                        "attachAlgoClOrdId": s["stop_id"],
                        "slTriggerPx": s["stop_price"],
                        "slTriggerPxType": "last",
                        "slOrdPx": "-1",
                    }
                ]
            s["used"] = format(D(s["used"]) + amount, "f")
        s.update(pending=order["clOrdId"], side=side, size=order["sz"], bar=bar, request=order)
        self.save("intent")
        info.update(used=s["used"], locked=s["locked"])
        receipt = call("trade/order", body=order)[0]
        check(receipt["sCode"] == "0" and receipt["clOrdId"] == s["pending"], "订单未确认")
