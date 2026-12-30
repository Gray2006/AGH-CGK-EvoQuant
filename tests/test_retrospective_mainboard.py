from dataclasses import replace
from decimal import Decimal as D

import pytest
from test_ashare_selection import fixture
from test_market_scan import raw, rows

from evoquant import ranked_cohort_replay as cr
from evoquant import retrospective_mainboard as retro
from evoquant.report import digest, encoded


def panel(tmp_path,n=65):
    cfg,_,b=fixture(n=n,count=12)
    symbols=["600001","600002","600003","600004"]
    data=[]
    for row in rows(b):
        if row[1] not in symbols:
            continue
        # Fixture's canonical prior is available from the preceding same-symbol close.
        old=next((x[5] for x in reversed(data) if x[1]==row[1]),None)
        prev=D(old) if old else D(row[8])/D("1.1")
        prev=cr._tick(prev)
        lo=cr._tick(prev*D(".9"))
        data.append([*row[:6],str(prev),row[6],row[7],row[8],str(lo)])
    csv_data=raw(retro.HEADER,data)
    f=tmp_path/"panel.csv"
    f.write_bytes(csv_data)
    spec={"schema":retro.INPUT,"dataset_kind":"synthetic","source":"synthetic price panel","revision":"fixture",
          "declared_license":"not applicable","calendar_source":"synthetic calendar","calendar":cfg["sessions"],
          "symbols":symbols,"bars_file":f.name,"bars_sha256":digest(csv_data),"limitations":["synthetic"]}
    p=tmp_path/"manifest.json"
    p.write_bytes(encoded(spec))
    return p,spec


def test_audit_and_replay_with_costs(tmp_path):
    p,_=panel(tmp_path)
    spec,bars=retro.load(p)
    a=retro.audit(spec,bars)
    assert a["complete_calendar_observations"] and not a["full_market_certified"]
    assert not a["historical_availability_certified"]
    report=retro.replay(spec,bars)
    assert report["outputs"]["cash"]["2"]["summary"]["closed_win_rate"] is None
    assert sum(x["summary"]["closed"] for x in report["outputs"]["trend5"].values())>0
    assert not report["automatic_promotion"] and not report["live_eligible"]


def test_missing_and_sha_rejection(tmp_path):
    p,spec=panel(tmp_path)
    f=tmp_path/spec["bars_file"]
    data=f.read_bytes().splitlines()
    new=b"\n".join(data[:4]+data[5:])+b"\n"
    f.write_bytes(new)
    with pytest.raises(ValueError,match="hash"):
        retro.load(p)
    spec["bars_sha256"]=digest(new)
    p.write_bytes(encoded(spec))
    cfg,bars=retro.load(p)
    assert len(retro.audit(cfg,bars)["missing_rows"])==1
    with pytest.raises(ValueError,match="incomplete"):
        retro.replay(cfg,bars)


def test_future_no_lookahead_and_unresolved_not_zero(tmp_path):
    p,_=panel(tmp_path)
    spec,bars=retro.load(p)
    i=30
    d=spec["calendar"][i]
    rank=retro._scores(spec,bars,i)
    later=spec["calendar"][i+1]
    s=next(iter(bars[later]))
    bars[later][s]=replace(bars[later][s],close=D(999))
    assert retro._scores(spec,bars,i)==rank
    row=retro._slot(s,d,later,spec["calendar"][i+2],bars,2)
    assert row["status"]=="unresolved" and row["net_pnl"] is None


def test_cli_and_desktop(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2
    p,_=panel(tmp_path)
    out=tmp_path/"report.json"
    args=["retrospective-mainboard","--manifest",str(p),"--replay"]
    assert main([*args,"--out",str(out)])==0
    assert main([*args,"--verify",str(out)])==0
    studio=Studio2(tmp_path/"work")
    for action in ("retrospective-mainboard-audit","retrospective-mainboard-replay"):
        token=studio._tools._register_selection(action,"retro_manifest",p)["token"]
        result=studio.run_action(action,{"retro_manifest":token})
        assert result["ok"],result
        assert len(result["result"]["rows"])==(1 if action.endswith("audit") else 9)


def test_lock_no_fill_and_lower_lock_unresolved(tmp_path):
    p,_=panel(tmp_path)
    spec,bars=retro.load(p)
    i=30
    d,e,x=spec["calendar"][i:i+3]
    s=spec["symbols"][0]
    b=bars[e][s]
    bars[e][s]=replace(b,opening=b.upper,high=b.upper)
    assert retro._slot(s,d,e,x,bars,1)["reason"]=="entry_upper_limit_proxy_block"
    bars[e][s]=b
    c=bars[x][s]
    bars[x][s]=replace(c,opening=c.lower,low=c.lower)
    row=retro._slot(s,d,e,x,bars,1)
    assert row["reason"]=="exit_lower_limit_proxy_block" and row["net_pnl"] is None
