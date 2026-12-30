from copy import deepcopy
from datetime import date, timedelta

import pytest
from test_market_scan import raw, rows
from test_retrospective_mainboard import panel

from evoquant import retrospective_mainboard as retro
from evoquant import retrospective_regimes as rr
from evoquant.report import digest, encoded


def study(tmp_path):
    p,cfg=panel(tmp_path,n=90)
    days=cfg["calendar"]
    future=[]
    day=date(2025,1,2)
    while len(future)<len(days):
        if day.weekday()<5:
            future.append(str(day))
        day+=timedelta(days=1)
    mapping=dict(zip(days,future,strict=True))
    data=rows((tmp_path/cfg["bars_file"]).read_bytes())
    for r in data:
        r[0]=mapping[r[0]]
    blob=raw(retro.HEADER,data)
    f=tmp_path/"evaluation.csv"
    f.write_bytes(blob)
    cp=deepcopy(cfg)
    cp.update(calendar=future,bars_file=f.name,bars_sha256=digest(blob))
    ep=tmp_path/"evaluation.json"
    ep.write_bytes(encoded(cp))
    master={"schema":rr.INPUT,"development_manifest":p.name,"development_sha256":digest(p.read_bytes()),
            "evaluation_manifest":ep.name,"evaluation_sha256":digest(ep.read_bytes())}
    path=tmp_path/"study.json"
    path.write_bytes(encoded(master))
    return path


def test_frozen_two_period_replay(tmp_path):
    path=study(tmp_path)
    spec,panels=rr.load(path)
    r=rr.evaluate(spec,panels)
    assert set(r["outputs"]["development"])==set(rr.BASELINES)|set(rr.CANDIDATES)
    chosen=r["frozen_candidate"]
    assert set(r["outputs"]["evaluation"])==set(rr.BASELINES)|({chosen} if chosen else set())
    assert not r["automatic_promotion"] and not r["live_eligible"]
    assert all(v["summary"]["planned"]==v["summary"]["dates"]*3 for arms in r["outputs"].values()
               for costs in arms.values() for v in costs.values())


def test_missing_signal_day_unknown_and_cash_comparator_known(tmp_path):
    path=study(tmp_path)
    _,panels=rr.load(path)
    cfg,bars=panels["development"]
    day=cfg["calendar"][20]
    bars[day].clear()
    r=rr.period(cfg,bars,("pullback","cash"))
    assert all(x["net_pnl"] is None for x in r["pullback"]["1"]["records"][0]["slots"])
    assert all(x["net_pnl"]=="0.00" for x in r["cash"]["1"]["records"][0]["slots"])


def test_future_perturbation_preserves_rank(tmp_path):
    path=study(tmp_path)
    _,panels=rr.load(path)
    cfg,bars=panels["development"]
    i=30
    first=rr.rank(cfg,bars,i,(*rr.BASELINES,*rr.CANDIDATES))
    bars[cfg["calendar"][i+1]].clear()
    assert rr.rank(cfg,bars,i,(*rr.BASELINES,*rr.CANDIDATES))==first


def test_ties_and_unknown_comparator_fail_gate():
    s={"dates":24,"qualified_fraction":1.,"closed":30,"closed_win_rate":.6,"unresolved":0,
       "mean_all_net_fraction":.01,"planned_win_lower":.4,"planned_win_upper":.4}
    a={k:{"summary":deepcopy(s)} for k in ("1","2")}
    b={k:a for k in rr.BASELINES}
    assert not rr.gate(a,b)
    better=deepcopy(a)
    better["2"]["summary"]["mean_all_net_fraction"]=.02
    assert rr.gate(better,b)
    b["trend20"]=deepcopy(a)
    b["trend20"]["2"]["summary"]["mean_all_net_fraction"]=None
    assert not rr.gate(better,b)


def test_manifest_tamper_and_cli_desktop(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2
    path=study(tmp_path)
    out=tmp_path/"result.json"
    args=["retrospective-regimes","--manifest",str(path)]
    assert main([*args,"--out",str(out)])==0
    assert main([*args,"--verify",str(out)])==0
    studio=Studio2(tmp_path/"work")
    token=studio._tools._register_selection("retrospective-regimes","retro_manifest",path)["token"]
    result=studio.run_action("retrospective-regimes",{"retro_manifest":token})
    assert result["ok"],result
    assert len(result["result"]["rows"])>=22
    f=tmp_path/"evaluation.json"
    f.write_bytes(f.read_bytes()+b"\n")
    with pytest.raises(ValueError,match="hash differs"):
        rr.load(path)
