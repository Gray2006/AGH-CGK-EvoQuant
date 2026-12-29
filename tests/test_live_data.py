import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from evoquant.cli import main
from evoquant.live_data import Quote, QuoteStore, QuoteTransportError, parse_okx, read_local_quote

T = 1_798_545_000_000


def make_quote(ts=T, *, provider="okx", instrument="BTC-USDT", delay=0, last="100.00"):
    market = "CRYPTO_SPOT" if provider == "okx" else "US_EQUITY"
    currency = "USDT" if provider == "okx" else "USD"
    return Quote(provider, market, instrument, currency, ts, delay, last, "99.99", "100.01")


def test_okx_payload_strict_identity_timestamp_and_spread():
    row = {
        "instType": "SPOT",
        "instId": "BTC-USDT",
        "ts": str(T),
        "last": "100.00",
        "bidPx": "99.99",
        "askPx": "100.01",
    }
    quote = parse_okx(json.dumps({"code": "0", "data": [row]}).encode(), "BTC-USDT")
    assert quote.normalized()["last"] == "100"
    for patch in ({"instType": "SWAP"}, {"instId": "OTHER"}, {"ts": "1.5"}, {"bidPx": "0"}, {"askPx": "10"}):
        with pytest.raises(ValueError):
            parse_okx(json.dumps({"code": "0", "data": [{**row, **patch}]}).encode(), "BTC-USDT")
    with pytest.raises(ValueError):
        parse_okx(json.dumps({"code": "1", "data": [row]}).encode(), "BTC-USDT")


def test_poll_persists_true_source_and_observation_age(tmp_path):
    p = tmp_path / "live.sqlite"
    book = QuoteStore.create(p)
    obs = book.poll_okx("BTC-USDT", fetcher=lambda _: (make_quote(), 55), clock=lambda: T + 100)
    assert obs["status"] == "fresh_snapshot" and obs["quote_age_ms"] == 100
    assert obs["round_trip_ms"] == 55 and obs["observed_at_ms"] == T + 100 and obs["samples"] == 1
    assert QuoteStore(p).status("okx", "CRYPTO_SPOT", "BTC-USDT", clock=lambda: T + 20_000)["status"] == "delayed"
    assert QuoteStore(p).status("okx", "CRYPTO_SPOT", "BTC-USDT", clock=lambda: T + 130_000)["status"] == "stale"
    assert obs["execution_enabled"] is False


def test_duplicate_older_conflicting_and_future_never_replace_latest(tmp_path):
    store = QuoteStore.create(tmp_path / "okx.sqlite")
    q = make_quote()
    a = store.poll_okx("BTC-USDT", fetcher=lambda _: (q, 20), clock=lambda: T + 100)
    b = store.poll_okx("BTC-USDT", fetcher=lambda _: (replace(q, last="100"), 25), clock=lambda: T + 3_000)
    assert b["last_result"] == "duplicate" and b["samples"] == 1
    assert b["observed_at_ms"] == a["observed_at_ms"]
    c = store.poll_okx("BTC-USDT", fetcher=lambda _: (replace(q, source_time_ms=T - 1), 30), clock=lambda: T + 6_000)
    assert c["last_result"] == "source_regressed" and c["status"] == "degraded_cached"
    d = store.poll_okx("BTC-USDT", fetcher=lambda _: (replace(q, last="100.02"), 30), clock=lambda: T + 9_000)
    assert d["last_result"] == "timestamp_conflict" and not d["fresh_for_display"]
    e = store.poll_okx(
        "BTC-USDT", fetcher=lambda _: (replace(q, source_time_ms=T + 20_001), 30), clock=lambda: T + 15_000
    )
    assert e["last_result"] == "future_timestamp" and e["samples"] == 1 and e["quote"] == a["quote"]


def test_failure_backoff_and_source_level_rate_limit(tmp_path):
    p = tmp_path / "quotes.sqlite"
    store = QuoteStore.create(p)
    a = store.poll_okx("BTC-USDT", fetcher=lambda _: (make_quote(), 10), clock=lambda: T + 100)
    calls = []

    def fail(_):
        calls.append(1)
        raise QuoteTransportError("http_429", 120_000)

    blocked = QuoteStore(p).poll_okx("ETH-USDT", fetcher=fail, clock=lambda: T + 200)
    assert blocked["skip_reason"] == "rate_limit_or_backoff" and not calls
    b = store.poll_okx("BTC-USDT", fetcher=fail, clock=lambda: T + 3_000)
    assert b["last_result"] == "http_429" and b["status"] == "degraded_cached" and b["quote"] == a["quote"]
    c = QuoteStore(p).poll_okx("ETH-USDT", fetcher=fail, clock=lambda: T + 4_000)
    assert c["skip_reason"] == "rate_limit_or_backoff" and len(calls) == 1
    assert b["last_success_ms"] == a["last_success_ms"]


def test_inflight_provider_gate_across_process_style_connections(tmp_path):
    p = tmp_path / "quotes.sqlite"
    QuoteStore.create(p)
    entered, finish = Event(), Event()

    def slow(_):
        entered.set()
        assert finish.wait(5)
        return make_quote(), 30

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(QuoteStore(p).poll_okx, "BTC-USDT", fetcher=slow, clock=lambda: T + 100)
        assert entered.wait(5)
        other = QuoteStore(p).poll_okx(
            "ETH-USDT", fetcher=lambda _: pytest.fail("must not fetch"), clock=lambda: T + 200
        )
        assert other["skip_reason"] == "rate_limit_or_backoff"
        finish.set()
        assert future.result()["samples"] == 1


def test_local_source_declared_delay_never_mislabeled_and_restart(tmp_path):
    p = tmp_path / "local.sqlite"
    store = QuoteStore.create(p)
    q = make_quote(provider="local:authorized", instrument="AAPL", delay=900_000)
    out = store.ingest_local(q, clock=lambda: T + 1)
    assert out["status"] == "delayed" and not out["fresh_for_display"]
    assert out["feed_mode"] == "user_declared_import"
    assert QuoteStore(p).status(q.provider, q.market, q.instrument, clock=lambda: T + 1) == out
    with pytest.raises(ValueError):
        store.ingest_local(make_quote(), clock=lambda: T + 1)


def test_quote_store_never_overwrites_or_mutates_arbitrary_existing_file(tmp_path):
    p = tmp_path / "important.txt"
    p.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        QuoteStore.create(p)
    assert p.read_bytes() == b"keep"


def test_invalid_local_json_and_impostor_provider(tmp_path):
    file = tmp_path / "quote.json"
    file.write_text('{"provider":"a","provider":"b"}')
    with pytest.raises(ValueError, match="duplicate"):
        read_local_quote(file)
    file.write_text(json.dumps(make_quote().normalized()))
    with pytest.raises(ValueError, match="local:"):
        read_local_quote(file)


def test_cli_import_and_status_are_offline(tmp_path, capsys):
    db = tmp_path / "cache.sqlite"
    file = tmp_path / "quote.json"
    file.write_text(json.dumps(make_quote(provider="local:feed", instrument="AAPL").normalized()))
    assert main(["live-import", "--db", str(db), "--input", str(file), "--create"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["samples"] == 1 and imported["quote"]["instrument"] == "AAPL"
    assert (
        main(
            [
                "live-status",
                "--db",
                str(db),
                "--provider",
                "local:feed",
                "--market",
                "US_EQUITY",
                "--instrument",
                "AAPL",
            ]
        )
        == 0
    )
    cached = json.loads(capsys.readouterr().out)
    assert cached["quote"] == imported["quote"] and cached["samples"] == 1


@pytest.mark.parametrize(
    ("market", "symbol", "currency"),
    [("CN_A", "600000.SH", "CNY"), ("HK_EQUITY", "0700.HK", "HKD"), ("CRYPTO_SPOT", "ETH-USDT", "USDT")],
)
def test_authorized_normalized_feeds_all_market_contracts(tmp_path, market, symbol, currency):
    store = QuoteStore.create(tmp_path / "market.sqlite")
    q = Quote("local:feed", market, symbol, currency, T, 0, "10.1", "10.0", "10.2")
    out = store.ingest_local(q, clock=lambda: T + 100)
    assert out["quote"]["market"] == market and out["quote"]["currency"] == currency
    assert out["feed_mode"] == "user_declared_import" and out["samples"] == 1
    assert out["execution_enabled"] is False


def test_cache_digest_corruption_detected(tmp_path):
    import sqlite3

    p = tmp_path / "quotes.sqlite"
    store = QuoteStore.create(p)
    store.poll_okx("BTC-USDT", fetcher=lambda _: (make_quote(), 1), clock=lambda: T + 1)
    with sqlite3.connect(p) as conn:
        conn.execute("UPDATE samples SET payload='{}'")
    with pytest.raises(ValueError, match="digest mismatch"):
        store.status("okx", "CRYPTO_SPOT", "BTC-USDT", clock=lambda: T + 2)


def test_late_provider_result_after_lease_cannot_replace_newer_snapshot(tmp_path):
    p = tmp_path / "quotes.sqlite"
    store = QuoteStore.create(p)
    enter, release = Event(), Event()

    def slow(_):
        enter.set()
        assert release.wait(5)
        return make_quote(), 100

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(store.poll_okx, "BTC-USDT", fetcher=slow, clock=lambda: T + 100)
        assert enter.wait(5)
        newer = QuoteStore(p).poll_okx(
            "BTC-USDT", fetcher=lambda _: (make_quote(T + 16_000), 20), clock=lambda: T + 16_100
        )
        assert newer["samples"] == 1
        release.set()
        old = future.result()
        assert old["skip_reason"] == "expired_request_lease" and old["quote"] == newer["quote"]
    assert store.status("okx", "CRYPTO_SPOT", "BTC-USDT", clock=lambda: T + 17_000)["samples"] == 1


def test_cli_degraded_poll_has_nonzero_exit_and_json_status(tmp_path, capsys, monkeypatch):
    from evoquant.desktop_service import invoke

    db = tmp_path / "quotes.sqlite"

    def fail(_self, _instrument):
        return {
            "last_result": "network_unavailable",
            "status": "degraded_cached",
            "skip_reason": None,
            "fresh_for_display": False,
        }

    monkeypatch.setattr(QuoteStore, "poll_okx", fail)
    args = ["live-poll", "--db", str(db), "--create"]
    assert main(args) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "degraded_cached"
    assert invoke(*args, accepted_statuses=(0, 3))["last_result"] == "network_unavailable"
    with pytest.raises(ValueError):
        invoke(*args)


def test_cli_skipped_poll_does_not_report_new_success(tmp_path, capsys, monkeypatch):
    def skip(_self, _instrument):
        return {
            "last_result": "accepted",
            "status": "fresh_snapshot",
            "skip_reason": "rate_limit_or_backoff",
            "fresh_for_display": True,
        }

    monkeypatch.setattr(QuoteStore, "poll_okx", skip)
    assert main(["live-poll", "--db", str(tmp_path / "quotes.sqlite"), "--create"]) == 3
    assert json.loads(capsys.readouterr().out)["skip_reason"] == "rate_limit_or_backoff"
