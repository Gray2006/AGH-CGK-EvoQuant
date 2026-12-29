import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from evoquant.paper import JournalIntegrityError, PaperJournal, read_events


def order(event_id, order_id, symbol="A", side="buy", lots=2, limit=400, fee=10):
    return {
        "id": event_id,
        "action": "submit",
        "order_id": order_id,
        "order": {"symbol": symbol, "side": side, "lots": lots, "limit": limit, "fee": fee},
    }


def fill(event_id, order_id, price, cash_delay=0):
    return {"id": event_id, "action": "fill", "order_id": order_id, "price": price, "cash_delay": cash_delay}


def advance(event_id):
    return {"id": event_id, "action": "advance"}


def test_restart_retry_conflicting_id_and_settlement(tmp_path):
    p = tmp_path / "paper.sqlite"
    j = PaperJournal.create(p, currency="USD", cash=1000)
    events = [order("a", "buy"), fill("b", "buy", 390)]
    first = j.apply_many(events)
    assert not any(x["replayed"] for x in first)
    old = j.status()
    assert old["state"]["available_cash"] == 210 and old["state"]["positions"] == {"A": 2}
    reopened = PaperJournal(p)
    repeated = reopened.apply_many(events)
    assert all(x["replayed"] for x in repeated)
    assert [x["head_sha256"] for x in repeated] == [x["head_sha256"] for x in first]
    assert reopened.status() == old
    with pytest.raises(ValueError, match="different content"):
        reopened.apply(fill("b", "buy", 389))
    with pytest.raises(ValueError, match="duplicate order ID"):
        reopened.apply(order("new", "buy", lots=1, limit=1, fee=0))
    assert reopened.status() == old
    reopened.apply_many([order("c", "sell", side="sell", limit=400, fee=0), fill("d", "sell", 410, 2)])
    assert reopened.status()["state"]["unsettled_cash"] == 820
    PaperJournal(p).apply(advance("e"))
    assert PaperJournal(p).status()["state"]["available_cash"] == 210
    PaperJournal(p).apply(advance("f"))
    assert PaperJournal(p).status()["state"]["available_cash"] == 1030


def test_atomic_batch_failure_and_duplicate_existing_receipts(tmp_path):
    j = PaperJournal.create(tmp_path / "paper.sqlite", currency="USD", cash=1000)
    original = j.status()
    with pytest.raises(ValueError, match="insufficient settled cash"):
        j.apply_many([order("a", "a"), order("b", "b", "B")])
    assert j.status() == original
    event = order("a", "a")
    out = j.apply_many([event, event])
    assert out[0]["replayed"] is False and out[1]["replayed"] is True
    assert out[0]["head_sha256"] == out[1]["head_sha256"]
    assert j.status()["event_count"] == 1
    old = j.status()
    with pytest.raises(ValueError, match="unknown or inactive"):
        j.apply_many([fill("b", "a", 399), fill("c", "a", 399)])
    assert j.status() == old


def test_two_writers_cannot_double_reserve(tmp_path):
    p = tmp_path / "journal.sqlite"
    PaperJournal.create(p, currency="USD", cash=1000)

    def try_order(key):
        try:
            return PaperJournal(p).apply(order(key, key))
        except ValueError as exc:
            assert "insufficient settled cash" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(try_order, ["a", "b"]))
    assert sum(x is not None for x in out) == 1
    status = PaperJournal(p).status()
    assert status["event_count"] == 1 and status["state"]["available_cash"] == 190


def session(event_id):
    return {
        "id": event_id,
        "action": "set_session",
        "rules": {"A": {"lower": 900, "upper": 1100, "buy": True, "sell": True}},
    }


def test_ashare_restart_rules_t_plus_one_and_expiry(tmp_path):
    p = tmp_path / "ashare.sqlite"
    j = PaperJournal.create(p, currency="CNY", cash=500000, kind="a_share")
    buy = order("b", "order", lots=100, limit=1000, fee=500)
    j.apply_many([session("a"), buy, fill("c", "order", 1000)])
    sell = order("d", "sell", side="sell", lots=100, limit=1000, fee=500)
    with pytest.raises(ValueError, match="sellable"):
        PaperJournal(p).apply(sell)
    j.apply(order("e", "expiry", lots=100, limit=1000, fee=500))
    PaperJournal(p).apply(advance("f"))
    status = PaperJournal(p).status()
    assert status["state"]["open_orders"] == {} and status["state"]["bought_today"] == {}
    j.apply_many([session("g"), sell, fill("h", "sell", 1050)])
    assert PaperJournal(p).status()["state"]["available_cash"] == 504000


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE events SET payload = replace(payload, '400', '401') WHERE seq=1",
        "DELETE FROM events WHERE seq=2",
        "UPDATE events SET state_hash='bad' WHERE seq=1",
        "UPDATE account SET head='bad'",
        "UPDATE events SET event_id='wrong' WHERE seq=1",
    ],
)
def test_tampering_blocks_reads_and_writes(tmp_path, sql):
    p = tmp_path / "paper.sqlite"
    j = PaperJournal.create(p, currency="USD", cash=1000)
    j.apply_many([order("a", "a"), fill("b", "a", 399)])
    with sqlite3.connect(p) as conn:
        conn.execute(sql)
    before = p.read_bytes()
    with pytest.raises(JournalIntegrityError):
        j.status()
    with pytest.raises(JournalIntegrityError):
        j.apply(advance("last"))
    assert p.read_bytes() == before


def test_existing_data_never_overwritten_and_no_implicit_creation(tmp_path):
    p = tmp_path / "data.csv"
    p.write_bytes(b"important")
    with pytest.raises(FileExistsError):
        PaperJournal.create(p, currency="USD", cash=1)
    assert p.read_bytes() == b"important"
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(ValueError):
        PaperJournal(missing)
    assert not missing.exists()


def test_strict_jsonl_and_invalid_events(tmp_path):
    p = tmp_path / "input.jsonl"
    p.write_text('{"id":"a","id":"b","action":"advance"}\n')
    with pytest.raises(ValueError, match="duplicate"):
        read_events(p)
    j = PaperJournal.create(tmp_path / "paper.sqlite", currency="USD", cash=1000)
    for event in [
        dict(advance("a"), unexpected=True),
        order("b", "order", lots=True),
        {"id": "c", "action": "live_trade"},
        {"id": "", "action": "advance"},
    ]:
        with pytest.raises(ValueError):
            j.apply(event)
    assert j.status()["event_count"] == 0


def test_cli_separate_process_reopen_and_retry(tmp_path):
    # Use entry point exactly as the end user does, with a source path for this checkout.
    src = str(Path(__file__).resolve().parents[1] / "src")
    db = tmp_path / "book.sqlite"
    events = tmp_path / "orders.jsonl"
    events.write_text("\n".join(json.dumps(x) for x in [order("a", "a"), fill("b", "a", 390)]), encoding="utf-8")

    def cli(*args):
        import os

        env = dict(os.environ, PYTHONPATH=src)
        out = subprocess.run(
            [sys.executable, "-m", "evoquant", *map(str, args)],
            env=env,
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(out.stdout)

    assert cli("paper-init", "--db", db, "--currency", "USD", "--cash", 1000)["status"] == "VERIFIED_SIMULATION"
    a = cli("paper-apply", "--db", db, "--events", events)
    b = cli("paper-apply", "--db", db, "--events", events)
    c = cli("paper-status", "--db", db)
    assert a["account"] == b["account"] == c
    assert all(r["replayed"] for r in b["receipts"])
    assert c["state"]["settled_cash"] == 210


def test_killed_writer_leaves_last_committed_checkpoint(tmp_path):
    p = tmp_path / "paper.sqlite"
    j = PaperJournal.create(p, currency="USD", cash=1000)
    j.apply(order("a", "a"))
    prior = j.status()
    # Actual abrupt process termination after uncommitted database writes.
    script = (
        "import os, sqlite3, sys;"
        "c=sqlite3.connect(sys.argv[1]);c.execute('PRAGMA cache_size=1');c.execute('BEGIN IMMEDIATE');"
        "c.execute(\"UPDATE account SET head='interrupted'\");"
        "c.execute(\"INSERT INTO events VALUES(2,'partial','{}','wrong','wrong','wrong')\");"
        "os._exit(91)"
    )
    out = subprocess.run([sys.executable, "-c", script, str(p)], check=False)
    assert out.returncode == 91
    assert PaperJournal(p).status() == prior
    assert PaperJournal(p).apply(fill("b", "a", 399))["seq"] == 2
