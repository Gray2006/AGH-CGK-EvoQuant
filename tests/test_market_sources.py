from datetime import datetime
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from evoquant import market_sources as m
from evoquant.fund_daily import CN

NOW = datetime(2026, 1, 8, 16, tzinfo=CN)


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.delenv("EVO_TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("EVO_AKSHARE_ROSTER", raising=False)
    monkeypatch.setattr(m, "request", lambda *a: pytest.fail("unexpected network"))
    monkeypatch.setattr(m.time, "sleep", lambda _: None)


def missing():
    raise HTTPError("https://example.invalid", 502, "unavailable", {}, None)


def six():
    return {code: [1000, 1100, 950, 100000000, "示例"] for code in m.SIX}


def wire(provider, ts="20260108150000"):
    a = ["0"] * 40
    if provider == "腾讯财经":
        a[1:7] = ["示例", "600519", "11.00", "9.50", "10", "1000"]
        a[30] = ts
        a[37] = "10000.00"
        return ('v_sh600519="' + "~".join(a) + '";').encode("gb18030")
    a[:4] = ["示例", "10", "9.50", "11.00"]
    a[8:10] = ["100000", "100000000.00"]
    a[30:32] = ["2026-01-08", "15:00:00"]
    return ('var hq_str_sh600519="' + ",".join(a) + '";').encode("gb18030")


@pytest.mark.parametrize("name", ["腾讯财经", "新浪财经"])
def test_prices(monkeypatch, name):
    monkeypatch.setattr(m, "request", lambda url: wire(name))
    assert m.quotes(NOW, ["600519"], name)["600519"] == six()["600519"]
    assert not m.quotes(NOW.replace(day=9), ["600519"], name)
    with pytest.raises(ValueError):
        m.quotes(NOW, ["600900"], name)


def test_fallback_and_conflict(monkeypatch):
    monkeypatch.setattr(m, "quotes", lambda *args: six())
    result, history = m.select(NOW, missing, fixed=True)
    assert result["provider"] == "腾讯财经" and result["cross_checked"] == 6
    assert history[0][1] == "服务返回 502"
    rows = six()
    rows["600519"][1] += 1
    result, history = m.select(NOW, lambda: {"rows": rows}, fixed=True)
    assert not result and "冲突" in history[-1][1]
    assert "600519 收盘" in history[-1][1]
    assert "腾讯财经" in history[-1][1] and "新浪财经" in history[-1][1]
    assert "11.01" in history[-1][1] and "11.00" in history[-1][1]


def test_no_partial_replacement(monkeypatch):
    monkeypatch.setattr(m, "quotes", lambda *args: {"600519": six()["600519"]})
    assert m.select(NOW, missing, fixed=True)[0] is None
    monkeypatch.setattr(m, "roster", lambda: list(m.SIX))
    assert m.select(NOW, missing)[0] is None
    with pytest.raises(ValueError):
        m.complete(six(), 3000)


def test_full_switch(monkeypatch):
    universe = [str(600000 + i) for i in range(3000)]
    monkeypatch.setattr(m, "roster", lambda: universe)

    def provider(now, codes, name):
        return {c: [1000, 1100, 950, 100000000, "示例"] for c in codes if c in universe}

    monkeypatch.setattr(m, "quotes", provider)
    result, _ = m.select(NOW, missing)
    assert result["provider"] == "腾讯财经" and len(result["rows"]) == 3000
    assert result["cross_checked"] == 3


def test_credentials_and_opt_in(monkeypatch):
    monkeypatch.setenv("EVO_TUSHARE_TOKEN", "example-only")
    monkeypatch.setenv("EVO_AKSHARE_ROSTER", "1")

    def denied(now, token):
        raise ValueError(token)

    monkeypatch.setattr(m, "tushare", denied)
    monkeypatch.setattr(m, "roster", missing)
    monkeypatch.setattr(m, "ak_roster", list)
    data, health = m.select(NOW, missing)
    assert data is None and "example-only" not in str(health)
    assert [r[0] for r in health] == ["东方财富", "授权日线", "新浪名单", "扩展名单"]


def test_spot_has_no_history_token(monkeypatch):
    feed = SimpleNamespace(poll=lambda symbol: {"error": "offline"})
    monkeypatch.setattr(m, "quotes", lambda *a, **k: {"600519": {"price": "10.00", "stamp": 1, "provider": "腾讯财经"}})
    q = m.display_quote(feed, "600519.SS")
    assert q["provider"] == "腾讯财经" and "token" not in q and q["through"] is None
    assert "error" in m.display_quote(feed, "AAPL")


def test_retry_does_not_erase_last_good_source(tmp_path, monkeypatch):
    from evoquant import fund_daily as daily

    class Clock(datetime):
        day_number = 8

        @classmethod
        def now(cls, tz=None):
            return NOW.replace(day=cls.day_number)

    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily.time, "time", lambda: Clock.now().timestamp())
    monkeypatch.setattr(daily, "scan", lambda now: {"total": 6, "rows": six()})
    monkeypatch.setattr(m, "quotes", lambda *a: six())
    original = daily.run(tmp_path, "均衡")
    assert original["sessions"] == 1 and original["cross_checked"] == 6
    assert original["provider"] == "东方财富"
    Clock.day_number = 9
    calls = []

    def conflict(*args):
        calls.append(args[-1])
        rows = six()
        rows["600519"][0] += 1
        return rows

    monkeypatch.setattr(m, "quotes", conflict)
    for _ in range(2):
        failed = daily.run(tmp_path, "均衡")
        assert failed["sessions"] == 1 and failed["source"] == original["source"]
        assert failed["day"] == original["day"] and "600519 开盘" in failed["health"][-1][1]
    assert calls == ["腾讯财经", "新浪财经"]
    monkeypatch.setattr(daily.time, "time", lambda: Clock.now().timestamp() + 3601)
    monkeypatch.setattr(
        daily, "scan", lambda now: {"total": 6, "rows": {k: [1100, 1110, 1100, *v[3:]] for k, v in six().items()}}
    )
    monkeypatch.setattr(m, "quotes", lambda *a: daily.scan(NOW)["rows"])
    assert daily.run(tmp_path, "均衡")["sessions"] == 2


def test_tushare_units_and_day(monkeypatch):
    import json

    day = "20260108"

    def request(url, body):
        assert url == "https://api.tushare.pro"
        q = json.loads(body)
        assert q["token"] == "fake"
        names = [[f"{600000 + i}.SH", "证券"] for i in range(3000)]
        rows = names if q["api_name"] == "stock_basic" else [[n, day, 10, 11, 9.5, 100000.001] for n, _ in names]
        return json.dumps({"code": 0, "data": {"fields": q["fields"].split(","), "items": rows}}).encode()

    monkeypatch.setattr(m, "request", request)
    assert m.tushare(NOW, "fake")["rows"]["600519"][:4] == [1000, 1100, 950, 100000001]
    with pytest.raises(ValueError):
        m.tushare(NOW.replace(day=9), "fake")
