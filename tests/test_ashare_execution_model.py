from copy import deepcopy

from test_ashare_selection import fixture
from test_market_scan import raw, rows

from evoquant import ashare_execution_model as ex
from evoquant import market_scan as ms
from evoquant.report import encoded


def with_cash(n=105,count=48):
    cfg,r,b=fixture(n=n,count=count)
    vals=rows(b)
    idx={d:i for i,d in enumerate(cfg["sessions"])}
    for rec in vals:
        if (idx[rec[0]]*3+int(rec[1]))%13==0:
            # A deterministic known no-fill opening at the upper limit.
            rec[2]=rec[3]=rec[8]
    return cfg,r,raw(ms.BARS,vals)


def test_separate_conditional_model_fit_with_known_cash():
    cfg,r,b=with_cash()
    report=ex.evaluate(cfg,r,b)
    fit=report["training"]
    assert fit["status"]=="frozen_training_only"
    assert fit["known"]==fit["cash"]+fit["closed"] and fit["cash"]>=25
    assert fit["closed_wins"]>=25 and fit["closed_losses"]>=25
    assert set(fit["models"])=={"fill","conditional_win","conditional_net","direct_net"}
    assert set(report["summary"]["calibration"])==set(ex.BASELINES)|{f"{a}:{t}" for a in ex.ARMS for t in ex.THRESHOLDS}
    assert set(report["summary"]["holdout"])==set(ex.BASELINES)|({report["chosen"]} if report["chosen"] else set())
    assert not report["eligible_for_manual_review"] and not report["live_eligible"]


def test_unknown_future_does_not_change_frozen_rank():
    cfg,r,b=with_cash(n=80)
    first=ex.evaluate(cfg,r,b)
    d=first["records"]["holdout"]["heuristic"][0]
    entry=d["costs"]["1"]["entry_date"]
    chosen=d["rank"]["selected"][0]["symbol"]
    altered=raw(ms.BARS,[v for v in rows(b) if v[:2]!=[entry,chosen]])
    new=ex.evaluate(cfg,r,altered)
    row=next(x for x in new["records"]["holdout"]["heuristic"] if x["decision"]==d["decision"])
    assert row["rank"]==d["rank"]
    assert row["costs"]["1"]["unresolved"]>=1
    assert new["training"]==first["training"] and new["chosen"]==first["chosen"]


def test_no_fill_distinguished_from_missing_training_label():
    cfg,r,b=with_cash(n=80)
    first=ex.evaluate(cfg,r,b)
    assert first["training"]["cash"]>0
    day=first["blocks"]["train"][15]
    target=cfg["sessions"][cfg["sessions"].index(day)+1]
    altered=raw(ms.BARS,[v for v in rows(b) if v[:2]!=[target,"600001"]])
    second=ex.evaluate(cfg,r,altered)
    assert second["training"]["unresolved"]>first["training"]["unresolved"]
    assert second["training"]["known"]<first["training"]["known"]


def test_ties_and_insufficient_evidence_reject():
    empty=ex._summary([])
    assert empty["costs"]["2"]["win_rate"] is None
    assert not ex._pass(empty,empty,empty)
    c={k:{"closed_fills":10,"win_rate":.6,"mean_all_cohort_net_return":.01,
          "planned_win_lower":.2,"planned_win_upper":.2} for k in ("1","2")}
    x={"dates":10,"costs":c}
    assert not ex._pass(x,x,x)
    y=deepcopy(x)
    y["costs"]["2"]["mean_all_cohort_net_return"]=.012
    assert ex._pass(y,x,x)


def test_sample_no_training():
    cfg,r,b=with_cash(n=60)
    cfg["dataset_kind"]="sample"
    report=ex.evaluate(cfg,r,b)
    assert report["training"]["status"]=="insufficient_training_evidence"
    assert report["chosen"] is None and not report["holdout_gate"]


def test_cli_and_desktop(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2
    cfg,r,b=with_cash(n=75)
    m,rr,bb,out=(tmp_path/x for x in ("manifest.json","roster.csv","bars.csv","result.json"))
    m.write_bytes(encoded(cfg))
    rr.write_bytes(r)
    bb.write_bytes(b)
    args=["ashare-execution-model","--manifest",str(m),"--roster",str(rr),"--bars",str(bb)]
    assert main([*args,"--out",str(out)])==0
    assert main([*args,"--verify",str(out)])==0
    studio=Studio2(tmp_path/"work")
    action="ashare-execution-model"
    tokens={k:studio._tools._register_selection(action,k,p)["token"] for k,p in
            (("scan_manifest",m),("scan_roster",rr),("scan_bars",bb),("scan_report",out))}
    result=studio.run_action(action,tokens)
    assert result["ok"],result
    assert len(result["result"]["rows"])>10


def test_safe_universe_is_full_and_not_capped_before_model_rank():
    cfg,r,b=with_cash(n=25)
    sessions,roster,data,late=ms._load(cfg,r,b)
    daily,_,_=ms._market_features(cfg,sessions,roster,data,late)
    day,prior=sessions[-1],sessions[-2]
    items=daily[day]
    expected={f.symbol for f in items if ex.AS._pick([f],"close_ge5","balanced",data[day],data[prior])["selected"]}
    assert ex._safe_symbols(items,data[day],data[prior])==expected
