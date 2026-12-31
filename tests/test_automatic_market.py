import json
import time
from urllib.error import HTTPError

import pytest

from evoquant import automatic_market as feed
from evoquant.studio2 import Studio2


def sample(symbol, now, volume=100000):
    stamps = [now - 86400 * i for i in reversed(range(301))]
    fields = {"open": [10] * 301, "close": [11 + (volume % 7) * (i % 5) for i in range(301)], "volume": [volume] * 301}
    meta = {
        "symbol": symbol,
        "regularMarketTime": now,
        "regularMarketPrice": 12.34,
        "currency": "USD",
        "dataGranularity": "1d",
        "gmtoffset": 0,
    }
    return json.dumps(
        {"chart": {"error": None, "result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [fields]}}]}}
    ).encode()


def test_desktop_online(tmp_path, monkeypatch):
    app = Studio2(tmp_path)
    app._market_feed = feed.DesktopMarket(app._tools)
    calls = []

    def query(symbol):
        calls.append(symbol)
        return sample(symbol, int(time.time()))

    monkeypatch.setattr(feed, "fetch", query)
    quote = app.market_quote("AAPL")
    assert "error" not in quote, quote
    assert quote["price"] == "12.34" and "token" not in quote
    for action in ["preview", "backtest", "rolling"]:
        result = app.run_action(action, {"market_symbol": "AAPL"})
        assert result["ok"], result.get("error")
        assert "AAPL" in result["result"]["market_source"]
    assert calls == ["AAPL"]
    assert not app.run_action("backtest", {})["ok"]


def test_validation():
    now = 1780000000
    raw = sample("AAPL", now)
    quote, snapshot = feed.decode(raw, "AAPL", now)
    assert len(snapshot.bars) == 300
    assert quote["price"] == "12.34"
    assert feed.decode(sample("AAPL", now, 0), "AAPL", now)[1] is None
    assert feed.decode(raw, "AAPL", now + 86400 * 20)[1] is None
    for symbol, clock in [("MSFT", now), ("AAPL", now - 1)]:
        with pytest.raises(ValueError):
            feed.decode(raw, symbol, clock)


def test_no_fallback_on_refusal(tmp_path, monkeypatch):
    app = Studio2(tmp_path)
    app._market_feed = feed.DesktopMarket(app._tools)
    calls = []

    def refuse(symbol):
        calls.append(symbol)
        raise HTTPError("url", 403, "denied", {}, None)

    monkeypatch.setattr(feed, "fetch", refuse)
    assert "error" in app.market_quote("../secret")
    assert "error" in app.market_quote("AAPL")
    assert not app.run_action("backtest", {"market_symbol": "MSFT"})["ok"]
    assert calls == ["AAPL"]


def test_online_allocation(tmp_path, monkeypatch):
    app = Studio2(tmp_path)
    app._market_feed = feed.DesktopMarket(app._tools)
    now = int(time.time())
    monkeypatch.setattr(feed, "fetch", lambda s: sample(s, now, 100000 + len(s)))
    result = app.allocation_preview(["AAPL", "IBM"], "100000", "均衡")
    assert result["ok"], result
    assert result["report"]["completed"] == 240
    assert not result["execution_enabled"]
    assert not app.allocation_preview(["AAPL", "AAPL"], "100000", "均衡")["ok"]
    assert not (tmp_path / "studio2-managed" / "managed").exists()


def trend_sample(symbol):
    import math

    item = json.loads(sample(symbol, 1780000000))
    data = item["chart"]["result"][0]
    factor = 1 if symbol == "AAPL" else 2
    prices = [round(30 + i * 0.025 + math.sin(i * factor / 13) * 1.6, 2) for i in range(301)]
    bars = data["indicators"]["quote"][0]
    bars["open"] = [prices[0], *prices[:-1]]
    bars["close"] = prices
    data["meta"]["regularMarketPrice"] = prices[-1]
    return json.dumps(item).encode()


def test_product_distribution(tmp_path, monkeypatch):
    app = Studio2(tmp_path)
    app._market_feed = feed.DesktopMarket(app._tools)
    monkeypatch.setattr(feed, "fetch", trend_sample)
    monkeypatch.setattr(feed.time, "time", lambda: 1780000000)
    symbols = ["AAPL", "IBM"]
    weights = {"保守": 30, "均衡": 50, "积极": 20}
    r = app.allocation_preview(symbols, "100001", weights)
    ps = r["products"]
    assert [p["principal_minor"] for p in ps] == [3000030, 5000050, 2000020]
    assert all(
        p["report"]["metrics"]["fills"] and p["nav_minor"][-1] == p["report"]["last"]["equity_minor"] for p in ps
    )
    from decimal import Decimal

    assert sum(p["estimate_minor"] - p["principal_minor"] for p in ps) == Decimal(r["estimate"]) * 100 - 10000100
    for bad in ({"均衡": 99}, {"均衡": 101, "积极": -1}, {"均衡": 100.0}):
        assert not app.allocation_preview(symbols, "100001", bad)["ok"]


def pool_sample(symbol):
    import math

    data = json.loads(trend_sample(symbol))
    item = data["chart"]["result"][0]
    k = list(feed.CANDIDATES).index(symbol) + 1
    prices = [round(30 + i * 0.02 + math.sin(i * k / 40), 2) for i in range(301)]
    item["meta"].update(currency="CNY", regularMarketPrice=prices[-1])
    item["indicators"]["quote"][0].update(open=[prices[0], *prices[:-1]], close=prices)
    return json.dumps(data).encode()


def test_automatic_preferences(tmp_path, monkeypatch):
    app = Studio2(tmp_path)
    app._market_feed = feed.DesktopMarket(app._tools)
    monkeypatch.setattr(feed, "fetch", pool_sample)
    monkeypatch.setattr(feed.time, "time", lambda: 1780000000)
    assert not app.automatic_fund("未知")["ok"]
    for risk, weights in feed.PREFERENCES.items():
        result = app.automatic_fund(risk)
        assert result["ok"], result.get("error")
        assert not result["execution_enabled"]
        assert sum(p["principal_minor"] for p in result["products"]) == 10000000
        for p in result["products"]:
            assert weights[p["name"]] == p["weight"]
            assert len(p["report"]["screen"]["scores"]) == 6
            assert len(p["nav_minor"]) == 240


def test_remember_preference(tmp_path):
    app = Studio2(tmp_path)
    assert app.fund_preference() == ""
    app.fund_preference("进取")
    assert Studio2(tmp_path).fund_preference() == "进取"
    with pytest.raises(ValueError):
        app.fund_preference("未知")
    assert app.fund_preference() == "进取"
    app.fund_preference("")
    assert app.fund_preference() == ""
