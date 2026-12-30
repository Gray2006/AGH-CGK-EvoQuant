import json
from datetime import datetime

import pytest

from evoquant import online
from evoquant.online_quotes import parse_minute
from evoquant.session_clock import SCHEMA, SessionClock


def instant(s):
    return int(datetime.fromisoformat(s).timestamp() * 1000)


def calendar():
    return {
        "schema": SCHEMA,
        "market": "CN_A",
        "source": "declared synthetic calendar",
        "known_at": "2026-12-01T00:00:00Z",
        "first_day": "2026-12-31",
        "last_day": "2027-01-01",
        "sessions": [
            {
                "date": "2026-12-31",
                "intervals": [
                    ["2026-12-31T01:30:00Z", "2026-12-31T03:30:00Z"],
                    ["2026-12-31T05:00:00Z", "2026-12-31T07:00:00Z"],
                ],
            },
            {"date": "2027-01-01", "intervals": []},
        ],
    }


def test_calendar_file_loader_refuses_malformed_input(tmp_path):
    p = tmp_path / "schedule.json"
    p.write_text(json.dumps(calendar()))
    assert SessionClock.from_path(p).market == "CN_A"
    p.write_text('{"schema":"a","schema":"b"}')
    with pytest.raises(ValueError, match="duplicate"):
        SessionClock.from_path(p)
    p.write_bytes(b" " * (512 * 1024 + 1))
    with pytest.raises(ValueError, match="512"):
        SessionClock.from_path(p)


def test_gateway_calendar_is_optional_and_wrong_market_rejected(tmp_path):
    root = tmp_path / "gateway"
    online.initialize(root)
    service = online.Online(root)
    try:
        assert not service.specs()["session_calendar_configured"]
        assert "session_clock" not in service.quote("600172")
    finally:
        service.close()
    obj = calendar()
    obj["market"] = "HK_EQUITY"
    with pytest.raises(ValueError, match="CN_A"):
        online.Online(root, session_calendar=SessionClock.from_dict(obj))
    # Invalid configuration must not leave the workspace locked.
    service = online.Online(root)
    service.close()


def test_authenticated_quote_endpoint_preserves_transport_and_closed_state(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    root = tmp_path / "gateway"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    now = [instant("2026-12-31T03:29:30Z")]
    calls = []
    raw = b'=([{"day":"2026-12-31 11:29:00","open":"7.55","high":"7.60","low":"7.52","close":"7.56","volume":"100","amount":"756"}]);'

    def fetch(symbol):
        calls.append(symbol)
        return parse_minute(raw, symbol, now[0])

    app = online.create_app(
        root,
        enable_sina=True,
        minute_fetch=fetch,
        clock=lambda: now[0],
        session_calendar=SessionClock.from_dict(calendar()),
    )
    with TestClient(app) as c:
        endpoint = "/api/v1/quote/600172"
        assert c.get(endpoint).status_code == 401
        assert c.get("/api/v1/catalog", headers=auth).json()["session_calendar_configured"]
        empty = c.get(endpoint, headers=auth).json()
        assert (
            empty["session_clock"]["calendar_state"] == "open"
            and not empty["session_clock"]["eligible_current_interval"]
        )
        assert not calls
        result = c.get(endpoint + "?refresh=true", headers=auth).json()
        assert result["freshness"] == "recent_minute" and result["session_clock"]["eligible_current_interval"]
        assert result["not_tick_realtime"] and not result["full_market_live"]
        now[0] = instant("2026-12-31T03:30:10Z")
        lunch = c.get(endpoint, headers=auth).json()
        assert lunch["session_clock"]["calendar_state"] == "session_break"
        assert lunch["freshness"] == "recent_minute" and not lunch["session_clock"]["eligible_current_interval"]
        now[0] = instant("2027-01-01T03:00:00Z")
        holiday = c.get(endpoint, headers=auth).json()
        assert holiday["freshness"] == "stale" and holiday["session_clock"]["calendar_state"] == "closed_date"
        assert not holiday["session_clock"]["eligible_current_interval"]
        now[0] = instant("2027-01-02T03:00:00Z")
        outside = c.get(endpoint, headers=auth).json()
        assert outside["session_clock"]["calendar_state"] == "unknown"
        assert calls == ["600172"]
        script = c.get("/static/app.js").text
        assert "日历状态" in script and "不是交易信号" in script and "未配置交易日历" in script
