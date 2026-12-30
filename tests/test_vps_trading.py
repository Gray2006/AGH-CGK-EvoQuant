import threading
import time
from decimal import Decimal as D

import pytest

from evoquant.okx_execution import Strategy, signal
from evoquant.vps_trading import Connections, Controller, server


class Exchange:
    mode = "demo"
    price = "100"
    confirmed = True
    lost = False

    def __init__(self):
        self.orders = []
        self.qty = "0"
        self.now = int(time.time() * 1000)
        self.bar = self.now // 3600000 * 3600000 - 3600000

    def call(self, path, params=None, *, body=None):
        inst = (params or body or {}).get("instId")
        if path == "account/config":
            return [{"uid": "123456", "posMode": "net_mode", "perm": "read_only,trade"}]
        if path == "trade/orders-pending":
            return []
        if path == "account/trade-fee":
            return [{"taker": "-0.001", "takerU": "-0.0005"}]
        if path == "public/funding-rate":
            return [
                {
                    "instId": inst,
                    "ts": self.now,
                    "fundingTime": self.now + 3600000,
                    "fundingRate": getattr(self, "funding", "0"),
                }
            ]
        if path == "account/balance":
            return [
                {
                    "totalEq": getattr(self, "equity", "200"),
                    "details": [
                        {
                            "ccy": "USDT",
                            "availBal": getattr(self, "available", "200"),
                            "eq": getattr(self, "equity", "200"),
                        },
                        {"ccy": "BTC", "cashBal": self.qty},
                    ],
                }
            ]
        if path == "account/positions":
            if self.orders and self.orders[-1]["instId"].endswith("SWAP"):
                return [
                    {
                        "instId": "BTC-USDT-SWAP",
                        "pos": self.qty,
                        "lever": self.lever,
                        "posSide": "net",
                        "mgnMode": "isolated",
                    }
                ]
            return []
        if path == "public/instruments":
            return [
                {
                    "instId": inst,
                    "state": "live",
                    "minSz": "0.001",
                    "lotSz": "0.001",
                    "tickSz": "0.01",
                    "ctVal": "0.01",
                    "ctValCcy": "BTC",
                    "ctType": "linear",
                    "settleCcy": "USDT",
                }
            ]
        if path == "market/candles":
            return [[self.bar - i * 3600000, 0, 0, 0, str(1000 - i), 0, 0, 0, "1"] for i in range(21)]
        if path == "market/ticker":
            return [{"ts": self.now, "instId": inst, "askPx": self.price, "bidPx": self.price}]
        if path == "account/set-leverage":
            self.lever = body["lever"]
            return [{}]
        if path == "account/leverage-info":
            return [{"instId": inst, "mgnMode": "isolated", "lever": self.lever if self.confirmed else "9"}]
        if path == "trade/order" and body:
            self.orders.append(body)
            self.qty = body["sz"] if body["side"] == "buy" else "0"
            if self.lost:
                raise TimeoutError
            return [{"clOrdId": body["clOrdId"], "sCode": "0"}]
        if path == "trade/order":
            order = self.orders[-1]
            return [
                {
                    **order,
                    "accFillSz": order["sz"],
                    "state": "filled",
                    "avgPx": order["px"],
                    "feeCcy": "USDT",
                    "fee": "-0.01",
                }
            ]
        raise AssertionError(path)


@pytest.mark.parametrize("instrument", ["BTC-USDT", "BTC-USDT-SWAP"])
def test_execution_recovery_and_exit(tmp_path, instrument):
    api = Exchange()
    path = tmp_path / "test.sqlite"
    strategy = Strategy(api, path, instrument, "20", "20", 3)
    api.lost = True
    with pytest.raises(TimeoutError):
        strategy.cycle()
    strategy.db.close()
    strategy = Strategy(api, path, instrument, "20", "20", 3)
    api.lost = False
    strategy.cycle()
    assert len(api.orders) == 1
    assert strategy.state["used"] == "20"
    api.price = "97"
    strategy.cycle()
    assert len(api.orders) == 2 and api.orders[1]["side"] == "sell"
    assert strategy.state["locked"]
    if instrument.endswith("SWAP"):
        assert api.lever == "3" and api.orders[1]["reduceOnly"] is True
        assert D(api.orders[0]["sz"]) == 20
    else:
        assert api.orders[0]["tdMode"] == "cash" and D(api.orders[0]["sz"]) == D(".2")
    with pytest.raises(ValueError):
        strategy.cycle()
    assert len(api.orders) == 2
    strategy.db.close()


def test_refuse_unverified_leverage_and_stale_quotes(tmp_path):
    api = Exchange()
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "20", "20", 3)
    api.confirmed = False
    with pytest.raises(ValueError, match="杠杆"):
        s.cycle()
    api.confirmed = True
    api.now -= 7000
    with pytest.raises(ValueError, match="报价"):
        s.cycle()
    assert not api.orders
    s.db.close()


def test_leverage_thresholds():
    api = Exchange()
    for change, expected in [(".003", 3), (".006", 2), (".015", 1), (".03", 1)]:
        bars = api.call("market/candles")
        for i, b in enumerate(bars):
            b[4] = str(D(100) * (1 + D(change)) ** (20 - i))
        _, long, level = signal(bars, api.now, 3)
        assert level == expected and long == (change != ".03")
        assert signal(bars, api.now, 1)[2] == 1


def test_control_loopback_demo_only(tmp_path):
    api = Exchange()
    s = Strategy(api, tmp_path / "db", "BTC-USDT", "20", "20")
    token = "X" * 40
    ctl = Controller(s, True)
    with server(ctl, token, 0) as http:
        t = threading.Thread(target=http.serve_forever, daemon=True)
        t.start()
        origin = f"http://127.0.0.1:{http.server_port}"
        client = Connections()
        try:
            assert not client.request("demo", "connect", origin, "Y" * 40)["ok"]
            for action in ("connect","quick","status","start","pause","forget"):
                assert not client.request("live", action, origin, token)["ok"]
            assert not api.orders and "live" not in client.sessions
            result = client.request("demo", "quick", origin, token)
            assert result["data"]["running"] and token not in str(result)
            assert client.request("demo", "status")["ok"] and len(api.orders) == 1
            assert not client.request("demo", "pause")["data"]["running"]
            assert not client.request("demo", "status")["data"]["pending"]
        finally:
            http.shutdown()
            t.join()
            s.db.close()


def test_read_only_server_and_wrong_challenge(tmp_path):
    api = Exchange()
    s = Strategy(api, tmp_path / "demo", "ETH-USDT", "15", "30")
    controller = Controller(s, False)
    challenge = controller.handle("status", "")["challenge"]
    with pytest.raises(ValueError):
        controller.handle("start", challenge)
    controller.enabled = True
    controller.handle("pause", "")
    with pytest.raises(ValueError):
        controller.handle("start", challenge)
    assert not api.orders
    s.db.close()


def test_transport_modes_and_private_headers(monkeypatch):
    from evoquant import okx_execution

    requests = []

    class Mock:
        status = 200

        def __init__(self, host, timeout):
            assert host == "www.okx.com"

        def request(self, method, path, body, headers):
            requests.append((method, path, body, headers))

        def getresponse(self):
            return self

        def read(self, size):
            return b'{"code":"0","data":[]}'

        def close(self):
            pass

    monkeypatch.setattr(okx_execution, "HTTPSConnection", Mock)
    for key in ("KEY", "SECRET", "PASSPHRASE"):
        monkeypatch.setenv(f"EVO_OKX_DEMO_{key}", "demo-test")
    with pytest.raises(ValueError, match="仅支持模拟盘"):
        okx_execution.OKX("live")
    assert not requests
    api = okx_execution.OKX("demo")
    api.call("market/ticker", {"instId": "BTC-USDT"})
    assert "OK-ACCESS-KEY" not in requests[-1][3]
    api.call("account/balance")
    headers = requests[-1][3]
    assert headers["OK-ACCESS-KEY"] == "demo-test"
    assert headers["x-simulated-trading"] == "1"
    assert headers["OK-ACCESS-SIGN"]
    api.mode="live"
    with pytest.raises(ValueError, match="仅支持模拟盘"):
        api.call("account/balance")
    assert len(requests)==2


def test_fee_budget_and_trailing_restart(tmp_path):
    api = Exchange()

    def strategy(limit):
        return Strategy(api, tmp_path / limit, "BTC-USDT", "20", "100", fee_budget=limit)

    s = strategy("0.039")
    s.cycle()
    assert s.info["fee_blocked"] and not api.orders
    s.db.close()
    s = strategy("0.04")
    s.cycle()
    assert D(s.info["round_trip_fee"]) == D(".04")
    api.price = "105"
    s.cycle()
    s.db.close()
    s = strategy("0.04")
    api.price = "103"
    s.cycle()
    assert s.state["locked"] and api.orders[-1]["side"] == "sell"
    for _ in range(2):
        assert s.snapshot()["fees"] == {"USDT": "0.02"}
    s.db.close()


def test_drawdown_caps_entry_and_exits(tmp_path):
    api = Exchange()
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "30", "100", 3)
    s.snapshot()
    api.equity = "188"
    s.cycle()
    assert api.lever == "1" and D(api.orders[0]["sz"]) == 10
    api.equity = "180"
    s.cycle()
    assert api.orders[-1]["reduceOnly"] and s.state["locked"]
    s.db.close()


class ShortExchange(Exchange):
    verified = True

    def call(self, path, params=None, *, body=None):
        if path == "trade/orders-algo-pending":
            if not self.orders or not self.verified:
                return []
            o = self.orders[0]
            sl = o["attachAlgoOrds"][0]
            return [
                {
                    "instId": o["instId"],
                    "state": "live",
                    "algoClOrdId": sl["attachAlgoClOrdId"],
                    "sz": o["sz"],
                    "side": "buy",
                    "slTriggerPx": sl["slTriggerPx"],
                }
            ]
        result = super().call(path, params, body=body)
        if path == "market/candles":
            for i, b in enumerate(result):
                b[4] = str(1000 + i)
        if path == "trade/order" and body:
            self.qty = "0" if body.get("reduceOnly") else "-" + body["sz"]
        return result


def test_short_native_verification_and_exit(tmp_path):
    api = ShortExchange()
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "30", "100", 3, shorts=True, native_stop=True)
    s.cycle()
    assert api.orders[0]["side"] == "sell" and D(api.orders[0]["attachAlgoOrds"][0]["slTriggerPx"]) == 102
    s.cycle()
    assert s.info["native_verified"]
    api.verified = False
    with pytest.raises(ValueError, match="止损未确认"):
        s.cycle()
    api.price = "103"
    s.cycle()
    assert api.orders[-1]["side"] == "buy" and api.orders[-1]["reduceOnly"]
    assert D(s.snapshot()["qty"]) == 0
    s.db.close()


def test_all_live_features_rejected_before_credentials_or_network(tmp_path):
    from evoquant.studio2 import Studio2

    api = Exchange()
    api.mode = "live"
    for options in ({}, {"shorts":True}, {"native_stop":True}):
        with pytest.raises(ValueError, match="仅支持模拟盘"):
            Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "30", "100", 3, **options)
    assert not (tmp_path/"db").exists() and not api.orders
    b=Studio2(tmp_path/"work")
    for action in ("connect","quick","status","start","pause","forget"):
        assert not b.trading("live",action)["ok"]
    assert not b._connections.sessions


def test_spot_base_fee_is_converted_once(tmp_path):
    class BaseFee(Exchange):
        def call(self, path, params=None, *, body=None):
            data = super().call(path, params, body=body)
            if path == "trade/order" and not body:
                data[0].update(feeCcy="BTC", fee="-0.0002")
                self.qty = "0.1998"
            return data

    s = Strategy(BaseFee(), tmp_path / "db", "BTC-USDT", "20", "100")
    s.cycle()
    for _ in range(2):
        info = s.snapshot()
        assert info["fees"] == {"BTC": "0.0002"}
        assert D(info["fee_spent"]) == D(".02") and info["qty"] == "0.1998"
    s.db.close()


@pytest.mark.parametrize(
    ("cash", "level", "amount", "rule"),
    [("40", None, 0, "突破确认"), ("65", 1, 10, "突破确认"), ("110", 2, 20, "动量确认"), ("160", 3, 30, "均线趋势")],
)
def test_free_cash_tiers(tmp_path, cash, level, amount, rule):
    api = Exchange()
    api.available = cash
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "30", "100", 3)
    s.cycle()
    assert s.info["entry_strategy"] == rule and D(s.info["reserved"]) == 40
    assert D(s.info["entry_limit"]) == amount
    if level:
        assert int(api.lever) == level and D(api.orders[0]["sz"]) == amount
        assert s.state["allocation"]["entry_strategy"] == rule
    else:
        assert not api.orders and not hasattr(api, "lever")
    s.db.close()


@pytest.mark.parametrize(("exchange", "funding"), [(Exchange, ".003"), (ShortExchange, "-.003")])
def test_net_filter_before_leverage_and_exit_unaffected(tmp_path, exchange, funding):
    api = exchange()
    api.funding = funding
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "20", "100", 3, shorts=True)
    s.cycle()
    assert s.info["entry_block"] == "净动量不足" and not hasattr(api, "lever")
    assert s.state["used"] == "0"
    api.funding = str(-D(funding))
    s.cycle()
    assert D(s.info["funding_bps"]) == 0 and len(api.orders) == 1
    api.available = "0"
    api.funding = "invalid"
    api.price = "103" if exchange == ShortExchange else "97"
    s.cycle()
    assert api.orders[-1]["reduceOnly"]
    s.db.close()


def test_equity_cap_and_config_binding(tmp_path):
    api = Exchange()
    path = tmp_path / "db"
    s = Strategy(api, path, "BTC-USDT", "20", "100", allocation_pct="4", slippage_bps="15")
    s.cycle()
    assert D(s.info["entry_limit"]) == 8 and D(s.info["cost_bps"]) == 50 and not api.orders
    s.db.close()
    s = Strategy(api, path, "BTC-USDT", "20", "100")
    with pytest.raises(ValueError, match="配置"):
        s.snapshot()
    s.db.close()


@pytest.mark.parametrize("cash", ["65", "110"])
def test_tighter_entry_confirmation(tmp_path, cash):
    class Pullback(Exchange):
        def call(self, path, params=None, *, body=None):
            data = super().call(path, params, body=body)
            if path == "market/candles":
                data[1][4] = "1001"
            return data

    api = Pullback()
    api.available = cash
    s = Strategy(api, tmp_path / "db", "BTC-USDT", "30", "100")
    s.cycle()
    assert s.info["entry_block"].startswith("等待") and not api.orders
    s.db.close()


class PoolExchange(Exchange):
    maximum = "12"
    shock = False

    def call(self, path, params=None, *, body=None):
        if path == "public/position-tiers":
            return [{"maxSz": "100", "mmr": "0.005", "maxLever": self.maximum}]
        if path == "market/candles":
            return [
                [
                    self.bar - i * 3600000,
                    0,
                    str(1300 if self.shock and i == 1 else 1001 - i),
                    str(999 - i),
                    str(1000 - i),
                    0,
                    0,
                    0,
                    "1",
                ]
                for i in range(116)
            ]
        return super().call(path, params, body=body)


@pytest.mark.parametrize(
    ("profile", "maximum", "shock", "expected"),
    [
        ("adaptive", "12", False, 8),
        ("balanced", "4", False, 4),
        ("conservative", "12", False, 2),
        ("growth", "12", True, 2),
    ],
)
def test_auto_leverage_and_pool(tmp_path, profile, maximum, shock, expected):
    api = PoolExchange()
    api.maximum, api.shock = maximum, shock
    s = Strategy(api, tmp_path / "db", "BTC-USDT-SWAP", "20", "100", "auto", pool_profile=profile)
    s.cycle()
    assert int(api.lever) == expected
    assert D(api.orders[0]["sz"]) <= 20
    weights = s.state["allocation"]["pool_weights"]
    assert 0 < sum(map(D, weights.values())) <= 1
    s.cycle()
    assert len(api.orders) == 1
    s.db.close()
