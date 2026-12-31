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
    assert result["cross_checked"] == 3000


def test_credentials_and_opt_in(monkeypatch):
    monkeypatch.setenv("EVO_TUSHARE_TOKEN", "example-only")
    monkeypatch.setenv("EVO_AKSHARE_ROSTER", "1")

    def denied(now, token, **kwargs):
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
        assert failed["day"] == original["day"] and "600519 开盘" in str(failed["health"])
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


def test_conflicts_removed_before_screen_and_holdings_reconciliation(monkeypatch):
    from evoquant import fund_daily as daily

    rows = {str(n): [1000, 1010, 1000, 300000000, "普通"] for n in range(600000, 603000)}
    rows["600519"][3] = 900000000
    account = daily.settle(None, rows, "均衡", 100)
    assert "600519" in account["plan"]
    held = daily.settle(account, {k: [1010, 1020, 1010, 300000000, "普通"] for k in rows}, "均衡", 100)
    cross = {"600519": [999, 1010, 1000, 300000000, "普通"]}
    monkeypatch.setattr(m, "quotes", lambda *args: {"600519": rows["600519"]})
    data, health = m.select(NOW, lambda: {"total": 3000, "rows": rows}, reference=lambda: {"rows": cross})
    assert data["quarantined"] == ["600519"] and data["cross_checked"] == 0
    assert len(data["rows"]) == 2999 and "600519" not in daily.rank(data["rows"], "均衡")
    assert "600519 开盘" in str(health)
    with pytest.raises(ValueError, match="持仓"):
        daily.settle(held, data["rows"], "均衡", 100)


def test_unpriced_holding_keeps_prior_account(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from evoquant import fund_daily as daily

    daily.run(tmp_path, "均衡", refresh=False)
    with closing(sqlite3.connect(tmp_path / "daily-simulation.sqlite")) as db, db:
        records = None
        for i in (1, 2):
            data = {
                "total": 6,
                "rows": {code: [1000 + 10 * i, 1010 + 10 * i, 1000 + 10 * i, 800000000, "样本"] for code in m.SIX},
            }
            records = daily.advance(db, f"2026-01-0{i}", data, "均衡")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(daily, "datetime", Clock)
    monkeypatch.setattr(daily, "scan", lambda now: {"total": 6, "rows": six()})
    monkeypatch.setattr(m, "quotes", lambda *a: six())
    result = daily.run(tmp_path, "均衡")
    assert result["equity"] == records[-1]["equity"] and result["sessions"] == 2
    assert "暂停持仓对账" in result["status"]


def test_full_reference_sample_does_not_end_verification(monkeypatch):
    rows = {str(n): [1000, 1100, 950, 100000000, "示例"] for n in range(600000, 603000)}
    rows.update(six())
    calls = []

    def fetch(now, codes, provider):
        assert 0 < len(codes) <= 80
        calls.append((provider, codes))
        if provider == "新浪财经":
            raise TimeoutError
        if len(calls) == 2:
            return {}
        return {code: rows[code] for code in codes}

    monkeypatch.setattr(m, "quotes", fetch)
    data, _ = m.select(NOW, lambda: {"total": len(rows), "rows": rows}, reference=lambda: {"rows": six()})
    assert data["cross_checked"] == len(rows) - 80
    assert set(data["verified_codes"]) == rows.keys() - set(calls[1][1])
    assert calls[-1] == ("新浪财经", calls[1][1])


def test_batch_outage_preserves_early_conflict_and_rechecks_remainder(monkeypatch):
    rows = {str(n): [1000, 1100, 950, 100000000, "示例"] for n in range(600000, 603000)}
    held = "602999"
    calls = []

    def fetch(now, codes, provider):
        calls.append((provider, codes))
        result = {c: rows[c].copy() for c in codes}
        if provider == "腾讯财经":
            if len(calls) > 1:
                raise ConnectionError
            result[held][1] += 1
        return result

    monkeypatch.setattr(m, "quotes", fetch)
    data, health = m.select(NOW, lambda: {"total": len(rows), "rows": rows}, priority={held})
    assert held in calls[0][1] and "连接异常" in str(health)
    assert data["quarantined"] == [held] and held not in data["rows"]
    assert data["cross_checked"] == 2999
    assert held not in data["verified_codes"]


def test_authorized_roster_survives_daily_denial(monkeypatch):
    import json

    def only_names(url, body):
        assert url == "https://api.tushare.pro"
        if json.loads(body)["api_name"] == "daily":
            raise HTTPError(url, 403, "denied", {}, None)
        names = [[f"{600000 + i}.SH", "证券"] for i in range(3000)]
        return json.dumps({"code": 0, "data": {"fields": ["ts_code", "name"], "items": names}}).encode()

    monkeypatch.setenv("EVO_TUSHARE_TOKEN", "example-token")
    monkeypatch.setattr(m, "request", only_names)
    monkeypatch.setattr(m, "quotes", lambda t, group, p: {c: [1100, 1200, 1000, 9000000, "示例"] for c in group})
    data, checks = m.select(NOW, missing)
    assert data["provider"] == "腾讯财经" and data["cross_checked"] == 3000
    assert len(data["roster"]) == 3000 and "example-token" not in str(data)
    assert ["授权名单", "可用，仅使用证券代码"] in checks
