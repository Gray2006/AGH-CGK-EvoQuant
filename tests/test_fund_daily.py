import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from evoquant import fund_daily as d


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(d.market_sources, "request", unavailable)
    monkeypatch.delenv("EVO_AKSHARE_ROSTER", raising=False)
    monkeypatch.delenv("EVO_TUSHARE_TOKEN", raising=False)


def sample(day):
    rows = {str(i): [1000 + day * 10, 1010 + day * 10, 1000 + day * 10, 200000000, "普通"] for i in range(8)}
    rows["8"] = [1000, 1010, 1000, 1000000000, "ST异常"]
    rows["9"] = [1000, 1010, 1000, 300, "低流动"]
    return {"total": 10, "rows": rows}


def test_recovery(tmp_path):
    d.run(tmp_path, "均衡", refresh=False)
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        for i in range(40):
            day = (datetime(2025, 1, 1) + timedelta(days=i)).date().isoformat()
            records = d.advance(db, day, sample(i), "均衡")
        assert len(d.advance(db, day, sample(i), "均衡")) == 40
        first = records[0]["products"]["均衡"]
        assert not first["positions"] and not set(first["selected"]) & {"8", "9"}
        second = records[1]["products"]["均衡"]
        assert second["positions"] == first["plan"] and second["fees"] > 0
        assert not d.review(records)["model_calls"]
        with pytest.raises(ValueError):
            d.advance(db, day, sample(0), "均衡")
    report = d.run(tmp_path, "均衡", refresh=False)
    assert report["sessions"] == 40 and report["periods"]["近一年"] is None
    assert report["periods"]["近一月"] > 0 and report["learning"]["scored"] == 29
    assert not report["execution_enabled"]
    assert d.run(tmp_path, "稳健", refresh=False)["sessions"] == 0
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        db.execute("UPDATE nav SET payload=? WHERE day=?", (json.dumps({}).encode(), day))
    with pytest.raises(ValueError):
        d.run(tmp_path, "均衡", refresh=False)


def test_missing_held_security():
    a = d.settle(None, sample(0)["rows"], "均衡", 100)
    b = d.settle(a, sample(1)["rows"], "均衡", 100)
    rows = sample(2)["rows"]
    del rows[next(iter(b["positions"]))]
    with pytest.raises(ValueError):
        d.settle(b, rows, "均衡", 100)


def test_complete_scan(monkeypatch):
    now = datetime(2025, 1, 2, 16, tzinfo=d.CN)

    def page(n):
        return {
            "total": 3000,
            "diff": [
                {
                    "f12": str(600000 + 100 * (n - 1) + i),
                    "f13": 1,
                    "f14": "证券",
                    "f124": int(now.timestamp()),
                    "f2": 11,
                    "f17": 10,
                    "f18": 10,
                    "f6": 100000000,
                }
                for i in range(100)
            ],
        }

    monkeypatch.setattr(d.time, "sleep", lambda _: None)
    monkeypatch.setattr(d, "page", page)
    assert len(d.scan(now)["rows"]) == 3000
    with pytest.raises(ValueError):
        d.scan(now + timedelta(days=1))
    monkeypatch.setattr(d, "page", lambda n: page(1))
    with pytest.raises(ValueError):
        d.scan(now)


def test_scheduler_once_and_cache(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 2, 16, tzinfo=d.CN)

    monkeypatch.setattr(d, "datetime", Clock)
    calls = []

    def fetch(now):
        calls.append(now)
        return sample(0)

    monkeypatch.setattr(d, "scan", fetch)
    assert d.run(tmp_path, "稳健")["sessions"] == 1
    assert d.run(tmp_path, "稳健")["sessions"] == 1
    assert d.run(tmp_path, "动态")["sessions"] == 1
    assert len(calls) == 1


def test_isolated_six_close(tmp_path, monkeypatch):
    from evoquant import automatic_market as market
    from evoquant.studio2 import Studio2

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 2, 16, tzinfo=d.CN)

    now = Clock.now()
    stamp = int(now.replace(hour=15).timestamp())

    def feed(symbol, close=11):
        return json.dumps(
            {
                "chart": {
                    "error": None,
                    "result": [
                        {
                            "meta": {
                                "symbol": symbol,
                                "regularMarketTime": stamp,
                                "currency": "CNY",
                                "gmtoffset": 28800,
                                "regularMarketPrice": 11,
                                "dataGranularity": "1d",
                            },
                            "timestamp": [stamp - 86400 * 3, stamp - 86400 * 2, stamp - 19800],
                            "indicators": {
                                "quote": [{"open": [10, 10, 10.9], "close": [10, 10.9, close], "volume": [10**8] * 3}]
                            },
                        }
                    ],
                }
            }
        ).encode()

    assert "session" not in market.decode(feed("600519.SS", 12), "600519.SS", now.timestamp())[0]
    monkeypatch.setattr(market, "fetch", feed)
    monkeypatch.setattr(d, "datetime", Clock)
    monkeypatch.setattr(d.time, "time", lambda: now.timestamp())
    monkeypatch.setattr(d, "scan", lambda now: (_ for _ in ()).throw(OSError()))
    ui = Studio2(tmp_path)
    ui._market_feed = market.DesktopMarket(ui._tools)
    ui.fund_preference("均衡")
    for _ in range(2):
        accounts = ui.daily_fund("均衡")["accounts"]
        assert accounts["mainland"]["sessions"] == 0
        assert accounts["fixed-six"]["sessions"] == 1
        assert accounts["fixed-six"]["count"] == 6
        assert accounts["fixed-six"]["pnl"] == 0
    assert (tmp_path / "daily-six.sqlite").is_file()
    assert not d.run(tmp_path, "均衡", refresh=False)["sessions"]


def test_forward_persisted_no_backfill(tmp_path, monkeypatch):
    d.run(tmp_path, "均衡", refresh=False)
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        for i in range(15):
            day = (datetime(2026, 1, 1) + timedelta(days=i)).date().isoformat()
            market = sample(i)
            if i != 12:
                market["verified_codes"] = list(market["rows"])
            records = d.advance(db, day, market, "均衡")
    assert "forecast" not in records[9] and records[10]["forecast"]["up"] == 0.5
    score = d.forward_scores(records)
    assert score["scored"] == 4 and score["checked_scored"] == 2
    monkeypatch.setattr(d, "learn", lambda records: {})
    assert d.run(tmp_path, "均衡", refresh=False)["forward"] == score
    del records[10]["forecast"]
    assert d.forward_scores(records)["scored"] == 3


def test_holdout_excludes_future(monkeypatch):
    fitted = []
    fit = d.fit_direction
    monkeypatch.setattr(d, "fit_direction", lambda series: fitted.append(series) or fit(series))
    nav = list(range(1000, 1240))
    result = d.frozen_holdout([{"nav_minor": nav}])
    assert fitted == [nav[:180]] and result["scored"] == 60 and result["brier"] < 0.25
    with pytest.raises(ValueError):
        d.frozen_holdout([{"nav_minor": nav[:120]}])


def test_partial_portfolio_reference():
    class Feed:
        def poll(self, symbol):
            if symbol == "601398.SS":
                return {"session": {"day": "2026-01-08", "open": "10.00", "close": "11.02"}}
            if symbol == "000858.SZ":
                return {"session": {"day": "2026-01-07", "open": "15", "close": "16"}}
            raise TimeoutError

    result = d.portfolio_reference(datetime(2026, 1, 8, 16, tzinfo=d.CN), Feed(), {"601398", "000858"})
    assert result["rows"] == {"601398": [1000, 1102]}


def test_roster_expiry_integrity_and_fresh_prices(tmp_path, monkeypatch):
    d.run(tmp_path, "均衡", refresh=False)
    now = datetime(2026, 1, 9, 16, tzinfo=d.CN)
    codes = [str(600000 + n) for n in range(3000)]
    market = {"roster": codes, "total": 3000, "rows": {"600000": [1, 2]}}
    raw = d.encoded(market)
    with sqlite3.connect(tmp_path / "daily-simulation.sqlite") as db:
        db.execute("INSERT INTO market VALUES(?,?,?)", ("2026-01-02", raw, d.digest(raw)))
        assert d.recent_roster(db, now + timedelta(days=1)) is None
        monkeypatch.setattr(d.time, "sleep", lambda _: None)
        monkeypatch.setattr(d.market_sources, "quotes", lambda t, group, p: {c: [100, 101] for c in group})
        data, health = d.market_sources.select(now, lambda: None, cached_roster=lambda: d.recent_roster(db, now))
        assert ["近期缓存名单", "可用"] in health
        assert "roster" not in data and data["rows"]["600000"] == [100, 101]
        db.execute("UPDATE market SET checksum='invalid'")
        with pytest.raises(ValueError):
            d.recent_roster(db, now)


def test_strict_independent_retry_and_observation(tmp_path, monkeypatch):
    class Clock(datetime):
        day_number = 2

        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, cls.day_number, 16, tzinfo=d.CN)

    monkeypatch.setattr(d, "datetime", Clock)
    market = sample(0)
    monkeypatch.setattr(d.market_sources, "select", lambda *a, **kw: (market, []))
    assert d.run(tmp_path, "均衡")["sessions"] == 1
    monkeypatch.setenv("EVO_REQUIRE_DUAL", "1")
    market.update(cross_checked=10, verified_codes=["wrong"] * 10)
    failed = d.run(tmp_path, "均衡")
    assert failed["strict"] and not failed["sessions"] and failed["operations"]["observed"] == 1
    assert d.run(tmp_path, "均衡")["operations"]["settled"] == 0
    market["verified_codes"] = list(market["rows"])
    monkeypatch.setattr(d.time, "time", lambda: 9999999999)
    result = d.run(tmp_path, "均衡")
    assert result["sessions"] == result["operations"]["verified"] == result["operations"]["observed"] == 1
    Clock.day_number = 6
    assert d.run(tmp_path, "均衡", refresh=False)["operations"]["missing_weekdays"] == 2
    monkeypatch.delenv("EVO_REQUIRE_DUAL")
    assert not d.run(tmp_path, "均衡", refresh=False)["operations"]["verified"]


def test_challenger_frozen_and_paired():
    nav = list(range(100, 280))
    report = d.frozen_holdout([{"nav_minor": nav}])
    assert report["challenger_brier"] == pytest.approx((10 / 138) ** 2)
    assert not report["deployment_allowed"]
    forecast = {"model": "nav-direction-v1", "up": 0.3, "through": "2026-01-02"}
    trial = {"model": "direction-transition-v1", "up": 0.6, "through": "2026-01-02"}
    records = [
        {"day": "2026-01-02", "equity": 10, "forecast": forecast, "challenger": trial},
        {"day": "2026-01-05", "equity": 11},
    ]
    result = d.forward_scores(records)
    assert result["paired"] == 1 and result["paired_challenger"] == pytest.approx(0.16)
    assert result["paired_reference"] == pytest.approx(0.49)
    trial["through"] = "2026-01-01"
    assert d.forward_scores(records)["paired"] == 0


def test_incremental_equivalence_and_legacy_restart(monkeypatch):
    from evoquant.research_models import _features, _predict

    prices = [1000 + (i * i + 13 * i) % 29 for i in range(140)]
    prices[30:35] = [990] * 5
    records = []
    for i, price in enumerate(prices):
        entry = {"equity": price}
        if i >= 10:
            original = json.dumps(records)
            state = d.next_checkpoint(records, price)
            assert json.dumps(records) == original
            entry["model_state"] = json.loads(json.dumps(state))
            series = prices[: i + 1]
            weights, loss = d.fit_direction(series)
            assert state["weights"] == weights and state["loss"] == loss
            assert state["next_up"] == _predict(weights, _features(series, i))
            assert (state["up"], state["total"]) == d.transition_counts(series)
        records.append(entry)
    legacy = [{"equity": price} for price in prices]
    assert d.learn(records) == d.learn(legacy)
    assert d.next_checkpoint(records, 980) == d.next_checkpoint(legacy, 980)
    monkeypatch.setattr(d, "fit_direction", lambda _: pytest.fail("unexpected full replay"))
    assert d.learn(records)["scored"] == 129
    assert d.next_checkpoint(records, 980)["observations"] == 141


def test_restart_reuses_checked_state_and_rejects_modified_weights(tmp_path, monkeypatch):
    d.run(tmp_path, "均衡", refresh=False)
    path = tmp_path / "daily-simulation.sqlite"
    with sqlite3.connect(path) as db:
        for i in range(12):
            day = (datetime(2025, 1, 1) + timedelta(days=i)).date().isoformat()
            d.advance(db, day, sample(i), "均衡")
    monkeypatch.setattr(d, "fit_direction", lambda _: pytest.fail("unexpected full replay"))
    result = d.run(tmp_path, "均衡", refresh=False)
    assert "model_state" not in result and result["learning"]["next_up"] == result["forecast"]["up"]
    with sqlite3.connect(path) as db:
        row = d.advance(db, "2025-01-13", sample(12), "均衡")[-1]
        row["model_state"]["weights"][0] += 1
        db.execute("UPDATE nav SET payload=? WHERE day=?", (d.encoded(row), row["day"]))
    with pytest.raises(ValueError, match="账本校验失败"):
        d.run(tmp_path, "均衡", refresh=False)
