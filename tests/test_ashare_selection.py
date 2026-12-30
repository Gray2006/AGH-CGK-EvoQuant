from decimal import Decimal as D
from random import Random

import pytest
from test_market_scan import dates, raw, rows

from evoquant import ashare_selection as sel
from evoquant import market_scan as ms
from evoquant import ranked_cohort_replay as cr
from evoquant.report import encoded


def fixture(n=96,count=48):
    days=dates(n)
    cfg={"schema":ms.SCHEMA,"as_of":days[-1]+"T10:00:00Z","sessions":days,"scope":"mainboard",
         "dataset_kind":"synthetic","source":"mechanism fixture","roster_source":"synthetic daily roster"}
    roster,bars=[],[]
    rng=Random(81)
    price=[D(20)+D(i)/10 for i in range(count)]
    for k,d in enumerate(days):
        for i in range(count):
            s=f"{600001+i:06d}"
            sector=f"sector{i%6}"
            prior=price[i]
            upper,lower=cr._tick(prior*D("1.1")),cr._tick(prior*D(".9"))
            sector_move=((k//7+i%6)%5-2)*.012
            movement=sector_move+rng.uniform(-.06,.08)
            op=min(upper,max(lower,cr._tick(prior*(1+D(str(rng.uniform(-.03,.03)))))))
            close=min(upper,max(lower,cr._tick(prior*(1+D(str(movement))))))
            hi=min(upper,cr._tick(max(op,close)*D("1.03")))
            lo=max(lower,cr._tick(min(op,close)*D(".98")))
            volume=100000+rng.randrange(200000)
            roster.append([d,s,sector,"normal",d+"T02:00:00Z"])
            bars.append([d,s,str(op),str(hi),str(lo),str(close),str(volume),str(close*volume),str(upper),d+"T07:30:00Z"])
            price[i]=close
    return cfg,raw(ms.ROSTER,roster),raw(ms.BARS,bars)


def test_full_causal_rank_and_sector_concentration():
    f=[ms.Feature(str(600001+i),"dominant" if i<9 else "other",(.7,)*len(ms.FEATURES),
                  (1-i/20,)*len(ms.FEATURES)) for i in range(12)]
    first=sel._pick(f,"limit_touch","baseline",{}, {})
    second=sel._pick(f,"limit_touch","diversified",{}, {})
    assert max(first["sector_counts"].values())==5
    assert max(second["sector_counts"].values())<=2 and second["unfilled"]==1
    assert second["probability"] is None
    assert second==sel._pick(list(reversed(f)),"limit_touch","diversified",{}, {})


def test_filters_one_price_unknown_and_lot_cost():
    n=len(ms.FEATURES)
    f=[ms.Feature(str(600001+i),f"s{i%3}",(.8,)*n,(.8,)*n) for i in range(4)]
    prior={x.symbol:ms.Bar(10.,10.,10.,10.,100.,1000.,11.) for x in f}
    prior[f[3].symbol]=ms.Bar(2000.,2000.,2000.,2000.,100.,200000.,2200.)
    bars={x.symbol:ms.Bar(10.,10.8,9.5,10.5,100.,1000.,11.) for x in f}
    bars[f[0].symbol]=ms.Bar(11.,11.,11.,11.,100.,1000.,11.)
    bars[f[1].symbol]=ms.Bar(10.,10.8,9.5,10.5,100.,1000.,None)
    bars[f[3].symbol]=ms.Bar(2000.,2100.,1950.,2000.,100.,200000.,2200.)
    r=sel._pick(f,"close_ge5","balanced",bars,prior)
    assert r["rejected"]=={"one_price_ceiling":1,"ordinary_band_unknown":1,"stressed_close_lot_unaffordable":1}
    assert [x["symbol"] for x in r["selected"]]==[f[2].symbol]


def test_real_proxy_cost_and_frozen_decision_before_future_labels():
    cfg,r,b=fixture()
    first=sel.evaluate(cfg,r,b)
    hold=first["records"]["holdout"]["intraday_ge5"]["diversified"]
    d=hold[0]["decision"]
    entry=hold[0]["costs"]["1"]["entry_date"]
    chosen=hold[0]["rank"]["selected"][0]["symbol"]
    altered=raw(ms.BARS,[v for v in rows(b) if v[:2]!=[entry,chosen]])
    second=sel.evaluate(cfg,r,altered)
    row=next(x for x in second["records"]["holdout"]["intraday_ge5"]["diversified"] if x["decision"]==d)
    assert row["rank"]==hold[0]["rank"]
    assert row["events"][0]["label"] is None
    assert row["costs"]["1"]["unresolved"]>=1
    assert first["chosen"]==second["chosen"]
    assert not any(first["eligible_for_manual_review"].values()) and first["live_eligible"] is False
    assert all(v["probability"] is None for group in first["latest_shadow_rankings"].values() for v in group.values())
    assert all(len(v["selected"])<=5 for group in first["latest_shadow_rankings"].values() for v in group.values())
    assert sum(x["costs"]["1"]["closed_fills"] for x in hold)>0
    assert all(x["costs"]["1"]["closed_fills"]>=0 for x in hold)


def test_no_trade_or_unknown_never_qualifies():
    empty=sel._summary([])
    assert empty["hit_lower"] is None and empty["costs"]["1"]["win_rate"] is None
    assert not sel._pass(empty,empty)
    assert sel._select(dict.fromkeys(sel.POLICIES,empty)) is None


def test_mainboard_only():
    cfg,r,b=fixture()
    cfg["scope"]="all"
    with pytest.raises(ValueError,match="mainboard"):
        sel.evaluate(cfg,r,b)


def test_cli_and_desktop(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2
    cfg,r,b=fixture(n=75)
    m,rr,bb,out=(tmp_path/x for x in ("manifest.json","roster.csv","bars.csv","result.json"))
    m.write_bytes(encoded(cfg))
    rr.write_bytes(r)
    bb.write_bytes(b)
    args=["ashare-selection","--manifest",str(m),"--roster",str(rr),"--bars",str(bb)]
    assert main([*args,"--out",str(out)])==0
    assert main([*args,"--verify",str(out)])==0
    studio=Studio2(tmp_path/"work")
    action="ashare-selection"
    tokens={k:studio._tools._register_selection(action,k,p)["token"] for k,p in
            (("scan_manifest",m),("scan_roster",rr),("scan_bars",bb),("scan_report",out))}
    result=studio.run_action(action,tokens)
    assert result["ok"],result
    assert len(result["result"]["rows"])>=64


def test_equal_performance_is_not_improvement():
    from copy import deepcopy
    costs={k:{"closed_fills":10,"win_rate":.6,"mean_all_cohort_net_return":.01} for k in ("1","2")}
    base={"dates":10,"selected":50,"known_fraction":1.,"hit_lower":.2,"hit_upper":.2,"costs":costs}
    assert not sel._pass(base,base)
    challenger=deepcopy(base)
    challenger["costs"]["2"]["mean_all_cohort_net_return"]=.012
    assert sel._pass(challenger,base)
    challenger["costs"]["2"]["mean_all_cohort_net_return"]=.009
    assert not sel._pass(challenger,base)
