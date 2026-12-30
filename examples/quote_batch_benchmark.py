"""Measure local SQLite cache processing only, synthetic feed, no network."""
from __future__ import annotations

import argparse
import math
import platform
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from evoquant.live_data import Quote, QuoteStore
from evoquant.report import encoded


def stats(values):
    order=sorted(values)
    return {"runs":len(values),"p50_ms":round(median(order),4),
            "p95_ms":round(order[max(0,math.ceil(.95*len(order))-1)],4),
            "max_ms":round(max(order),4)}


def timed(fn):
    start=perf_counter_ns()
    result=fn()
    return result,(perf_counter_ns()-start)/1e6


def run(symbols=4000,changes=400,rounds=10):
    if not 1<=symbols<=6500 or not 1<=changes<=symbols or not 2<=rounds<=30:
        raise ValueError("bounded benchmark")
    names=[f"{600000+i:06d}" for i in range(symbols)]
    def quotes(ids,t):
        return [Quote("local:benchmark","CN_A",s,"CNY",t,0,"10.02","10.01","10.03") for s in ids]
    with TemporaryDirectory() as d:
        a=QuoteStore.create(Path(d)/"single.sqlite")
        b=QuoteStore.create(Path(d)/"batch.sqlite")
        current=1_000_100
        first=quotes(names,current-100)
        one,t1=timed(lambda:[a.ingest_local(q,clock=lambda:current) for q in first])
        out,t2=timed(lambda:b.ingest_local_batch(first,clock=lambda:current))
        if one!=out:
            raise RuntimeError("initial status differs")
        single,batch,read=[],[],[]
        for i in range(rounds):
            current+=1000
            ids=[names[(i*changes+j)%symbols] for j in range(changes)]
            qs=quotes(ids,current-100)
            x,ta=timed(lambda qs=qs,stamp=current:[a.ingest_local(q,clock=lambda:stamp) for q in qs])
            y,tb=timed(lambda qs=qs,stamp=current:b.ingest_local_batch(qs,clock=lambda:stamp))
            if x!=y:
                raise RuntimeError("incremental output differs")
            single.append(ta)
            batch.append(tb)
            z,tr=timed(lambda stamp=current:b.status_many("local:benchmark","CN_A",names,clock=lambda:stamp))
            expected=a.status_many("local:benchmark","CN_A",names,clock=lambda stamp=current:stamp)
            if z!=expected:
                raise RuntimeError("full consistent snapshot differs")
            read.append(tr)
    return {"schema":"evoquant.local-quote-benchmark/1","dataset_kind":"synthetic","python":platform.python_version(),
            "platform":platform.system(),"symbols":symbols,"changed_per_batch":changes,"rounds":rounds,
            "initial_single_ms":round(t1,4),"initial_batch_ms":round(t2,4),
            "initial_speedup":round(t1/t2,4),"incremental_single":stats(single),"incremental_batch":stats(batch),
            "incremental_speedup_p50":round(median(single)/median(batch),4),"full_cache_read":stats(read),
            "equivalent_all_statuses":True,"network_calls":0,"provider_latency_measured":False,
            "warning":"Local cache benchmark on artificial normalized quotes, not real market speed or full-market connectivity."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--symbols",type=int,default=4000)
    p.add_argument("--changes",type=int,default=400)
    p.add_argument("--rounds",type=int,default=10)
    args=p.parse_args()
    result=run(args.symbols,args.changes,args.rounds)
    with args.out.open("xb") as f:
        f.write(encoded(result))


if __name__=="__main__":
    main()
