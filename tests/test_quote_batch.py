from dataclasses import replace

import pytest

from evoquant.live_data import BATCH_SCHEMA, Quote, QuoteStore, read_local_quote_batch
from evoquant.report import encoded


def quotes(n=8,stamp=100000):
    return [Quote("local:fixture","CN_A",f"60{i:04d}","CNY",stamp,0,"10.02","10.01","10.03") for i in range(n)]


def test_batch_same_exact_status_as_single_and_consistent_read(tmp_path):
    a=QuoteStore.create(tmp_path/"single.sqlite")
    b=QuoteStore.create(tmp_path/"batch.sqlite")
    items=quotes()
    now=lambda:100100
    one=[a.ingest_local(q,clock=now) for q in items]
    assert b.ingest_local_batch(items,clock=now)==one
    assert b.status_many("local:fixture","CN_A",[q.instrument for q in items],clock=now)==one
    later=[replace(q,source_time_ms=100200,last="10.03") for q in items[::2]]
    future_clock=lambda:100250
    expected=[a.ingest_local(q,clock=future_clock) for q in later]
    assert b.ingest_local_batch(later,clock=future_clock)==expected
    assert a.status_many("local:fixture","CN_A",[q.instrument for q in items],clock=future_clock)==b.status_many(
        "local:fixture","CN_A",[q.instrument for q in items],clock=future_clock)


def test_batch_invalid_reject_before_mutation(tmp_path):
    s=QuoteStore.create(tmp_path/"batch.sqlite")
    q=quotes()
    with pytest.raises(ValueError,match="duplicate"):
        s.ingest_local_batch([q[0],q[0]],clock=lambda:100100)
    with pytest.raises(ValueError,match="one source"):
        s.ingest_local_batch([q[0],replace(q[1],provider="local:other")],clock=lambda:100100)
    assert all(r["samples"]==0 for r in s.status_many("local:fixture","CN_A",[x.instrument for x in q]))


def test_batch_conflict_future_and_previous_unchanged(tmp_path):
    s=QuoteStore.create(tmp_path/"batch.sqlite")
    q=quotes(n=3)
    s.ingest_local_batch(q,clock=lambda:100100)
    changed=[replace(q[0],last="10.03"),replace(q[1],source_time_ms=999999),replace(q[2],source_time_ms=100150)]
    result=s.ingest_local_batch(changed,clock=lambda:100200)
    assert [r["last_result"] for r in result]==["timestamp_conflict","future_timestamp","accepted"]
    assert not result[0]["fresh_for_display"] and not result[1]["fresh_for_display"]
    assert result[0]["quote"]["last"]=="10.02" and result[1]["samples"]==1 and result[2]["samples"]==2


def test_batch_transaction_rolls_back_internal_failure(tmp_path,monkeypatch):
    s=QuoteStore.create(tmp_path/"batch.sqlite")
    q=quotes(n=4)
    previous=s._record
    def fail(db,key,quote,current,rtt):
        if quote.instrument==q[2].instrument:
            raise RuntimeError("controlled failure")
        return previous(db,key,quote,current,rtt)
    monkeypatch.setattr(s,"_record",fail)
    with pytest.raises(RuntimeError):
        s.ingest_local_batch(q,clock=lambda:100100)
    assert all(r["samples"]==0 for r in s.status_many("local:fixture","CN_A",[x.instrument for x in q]))


def test_batch_file_cli_and_studio(tmp_path):
    from dataclasses import asdict

    from evoquant.cli import main
    from evoquant.live_data import now_ms
    from evoquant.studio2 import Studio2

    source=tmp_path/"quotes.json"
    items=quotes(stamp=now_ms()-100)
    source.write_bytes(encoded({"schema":BATCH_SCHEMA,"quotes":[asdict(q) for q in items]}))
    assert read_local_quote_batch(source)==tuple(items)
    db=tmp_path/"actual.sqlite"
    assert main(["live-import-batch","--db",str(db),"--input",str(source),"--create"])==0
    store=QuoteStore(db)
    assert all(r["samples"]==1 for r in store.status_many("local:fixture","CN_A",[q.instrument for q in items]))
    studio=Studio2(tmp_path/"work")
    action="quote-import-batch"
    token=studio._tools._register_selection(action,"quote_batch",source)["token"]
    result=studio.run_action(action,{"quote_batch":token})
    assert result["ok"],result
    assert len(result["result"]["rows"])==9
