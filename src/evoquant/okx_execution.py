"""VPS-only OKX spot / isolated net long strategy. No desktop credentials."""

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

INSTRUMENTS = ("BTC-USDT", "ETH-USDT", "BTC-USDT-SWAP", "ETH-USDT-SWAP")


def check(ok, message):
    if not ok:
        raise ValueError(message)


class OKX:
    def __init__(self, mode):
        check(mode in ("demo", "live"), "模式无效")
        self.mode = mode
        prefix = "EVO_OKX_" + mode.upper() + "_"
        self.key, self.secret, self.passphrase = (os.environ[prefix + k] for k in ("KEY", "SECRET", "PASSPHRASE"))

    def call(self, path, params=None, *, body=None):
        target = "/api/v5/" + path + ("?" + urlencode(params) if params else "")
        method = "GET" if body is None else "POST"
        payload = "" if body is None else json.dumps(body, separators=(",", ":"))
        headers = {"Content-Type": "application/json", "x-simulated-trading": "1" if self.mode == "demo" else "0"}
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


def signal(candles, now, max_leverage):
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
    return bars[-1][0], long, min(level, max_leverage) if long else 1


class Strategy:
    def __init__(self, api, db_path, instrument, amount, budget, leverage=1):
        check(instrument in INSTRUMENTS and type(leverage) is int and 1 <= leverage <= 3, "品种或杠杆不支持")
        self.api, self.inst, self.amount, self.budget = api, instrument, D(amount), D(budget)
        check(0 < self.amount <= self.budget and self.budget.is_finite(), "需要正数开仓额度")
        self.swap = instrument.endswith("-SWAP")
        self.leverage = leverage if self.swap else 1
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
            if s["side"] == "buy":
                if not self.swap and order["feeCcy"] == self.inst.split("-")[0]:
                    size += D(order["fee"])
                check(size > 0 and D(order["avgPx"]) > 0, "成交回报异常")
                s.update(qty=str(size), basis=order["avgPx"])
            else:
                s["qty"] = str(D(s["qty"]) - size)
        s["last_order"] = {k: order.get(k) for k in ("ordId", "side", "state", "avgPx", "accFillSz", "fee", "feeCcy")}
        s["pending"] = None
        self.save("reconciled")

    def snapshot(self):
        call = self.api.call
        s = self.state
        cfg = call("account/config")[0]
        uid = cfg["uid"]
        check(
            uid and cfg["posMode"] == "net_mode" and "withdraw" not in cfg["perm"].split(","),
            "需要无提现权限的单向账户",
        )
        binding = {**self.profile, "uid": uid}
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
                    and D(pos["lever"]) <= self.leverage,
                    "存在非托管持仓",
                )
                actual_leverage = pos["lever"]
                qty = D(pos["pos"])
        check(qty == D(s["qty"]) and qty >= 0, "持仓不一致")
        self.info = {
            "uid_tail": uid[-4:],
            "actual_leverage": actual_leverage,
            "available": str(usdt),
            "qty": str(qty),
            "used": s["used"],
            "last_order": s.get("last_order"),
            "locked": s["locked"],
            "can_trade": "trade" in cfg["perm"].split(","),
            "checked": int(time.time()),
        }
        return self.info

    def cycle(self):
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
        bars = call("market/candles", {**params, "bar": "1H", "limit": "24"})
        bar, long, level = signal(bars, int(time.time() * 1000), self.leverage)
        info.update(signal="long" if long else "cash", target_leverage=level)
        qty = D(s["qty"])
        if not qty:
            check(not s["locked"], "已触发止损锁定")
            if not long or bar <= s["bar"]:
                return
            check(
                D(s["used"]) + self.amount <= self.budget and D(info["available"]) >= self.amount * D("1.01"),
                "超出预算或余额不足",
            )
            if self.swap:
                lev = {**params, "mgnMode": "isolated"}
                call("account/set-leverage", body={**lev, "lever": str(level)})
                actual = call("account/leverage-info", lev)[0]
                check(
                    actual["instId"] == self.inst and actual["mgnMode"] == "isolated" and D(actual["lever"]) == level,
                    "杠杆未确认",
                )
        quote = call("market/ticker", params)[0]
        check(quote["instId"] == self.inst and 0 <= int(time.time() * 1000) - int(quote["ts"]) <= 5000, "报价过期")
        bid, ask = D(quote["bidPx"]), D(quote["askPx"])
        check(0 < bid <= ask, "盘口异常")
        stop = qty and bid <= D(s["basis"]) * D("0.98")
        if qty and long and not stop and not s["locked"]:
            return
        if not qty:
            check(ask / bid <= D("1.002"), "价差过大")
        price = bid if qty else ask
        size = qty if qty else self.amount / (unit * price)
        size = (size / lot).to_integral_value(rounding=ROUND_DOWN) * lot
        check(size >= D(spec["minSz"]), "不足最小交易量")
        side = "sell" if qty else "buy"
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
            s["used"] = str(D(s["used"]) + self.amount)
        if stop:
            s["locked"] = True
        s.update(pending=order["clOrdId"], side=side, size=order["sz"], bar=bar, request=order)
        self.save("intent")
        info.update(used=s["used"], locked=s["locked"])
        receipt = call("trade/order", body=order)[0]
        check(receipt["sCode"] == "0" and receipt["clOrdId"] == s["pending"], "订单未确认")
