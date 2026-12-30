from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from test_market_scan import fixture, raw, rows

from evoquant import market_archive as a
from evoquant import market_scan as s
from evoquant.cli import main
from evoquant.report import encoded

ROOT=Path(__file__).resolve().parents[1]


def setup(tmp_path,count=22):
    cfg,r,b=fixture(n=count)
    archive=a.MarketArchive.create(tmp_path/"data.sqlite",kind=cfg["dataset_kind"],scope=cfg["scope"],
                                   source=cfg["source"],roster_source=cfg["roster_source"])
    rr,bb=rows(r),rows(b)
    days=[(d,d+"T08:00:00Z",raw(s.ROSTER,[x for x in rr if x[0]==d]),raw(s.BARS,[x for x in bb if x[0]==d]))
          for d in cfg["sessions"]]
    return archive,cfg,r,b,days


def test_daily_archive_exact_scanner_export_and_reopen(tmp_path):
    h,cfg,r,b,days=setup(tmp_path)
    for day in days:
        out=h.append(*day)
        assert not out["replayed"] and out["coverage"]["observed"]==20
    h=a.MarketArchive(h.path)
    assert h.status()["capture_count"]==22
    repeated=h.append(*days[-1])
    assert repeated["replayed"] and h.status()["capture_count"]==22
    assert h.inputs(cfg["sessions"],cfg["as_of"])==(cfg,r,b)
    exported=h.export(cfg["sessions"],cfg["as_of"],tmp_path/"export")
    assert s.scan_files(exported/"manifest.json",exported/"roster.csv",exported/"bars.csv")==s.scan(cfg,r,b)
    assert h.scan(cfg["sessions"],cfg["as_of"])==s.scan(cfg,r,b)
    with pytest.raises(FileExistsError):
        h.export(cfg["sessions"],cfg["as_of"],exported)


def test_date_conflict_asof_and_calendar_fail_closed(tmp_path):
    h,cfg,_,_,days=setup(tmp_path)
    for i,day in enumerate(days):
        if i!=10:
            h.append(*day)
    with pytest.raises(ValueError,match="calendar"):
        h.inputs(cfg["sessions"],cfg["as_of"])
    with pytest.raises(ValueError,match="chronological"):
        h.append(*days[10])
    before=h.status()
    d,_t,r,b=days[-1]
    with pytest.raises(ValueError,match="conflicting"):
        h.append(d,d+"T09:00:00Z",r,b)
    with pytest.raises(ValueError,match="captured after"):
        h.inputs(cfg["sessions"][-11:],days[-1][0]+"T07:30:00Z")
    assert h.status()==before


@pytest.mark.parametrize("sql",["UPDATE captures SET bars=X'00' WHERE seq=1",
                                 "UPDATE captures SET previous='bad' WHERE seq=1",
                                 "DELETE FROM captures WHERE seq=1",
                                 "UPDATE archive SET head='bad'"])
def test_tamper_no_new_capture(tmp_path,sql):
    h,_,_,_,days=setup(tmp_path)
    h.append(*days[0])
    with sqlite3.connect(h.path) as conn:
        conn.execute(sql)
    before=h.path.read_bytes()
    with pytest.raises(ValueError):
        h.append(*days[1])
    assert h.path.read_bytes()==before


def test_future_arrival_and_misdated_roster_reject(tmp_path):
    h,_,_,_,days=setup(tmp_path)
    d,t,r,b=days[0]
    values=rows(b);values[0][-1]=d+"T09:00:00Z"
    assert h.status()["capture_count"]==0
    with pytest.raises(ValueError,match="after capture"):
        h.append(d,t,r,raw(s.BARS,values))
    wrong=rows(r);wrong[0][0]=days[1][0]
    with pytest.raises(ValueError):
        h.append(d,t,raw(s.ROSTER,wrong),b)
    assert h.status()["capture_count"]==0


def test_actual_process_loss_before_after_append_commit(tmp_path):
    h,_,_,_,days=setup(tmp_path)
    h.append(*days[0]); start=h.status()
    d,t,r,b=days[1]
    rp,bp=tmp_path/"roster.csv",tmp_path/"bars.csv"
    rp.write_bytes(r);bp.write_bytes(b)
    script="""
import sys, os
from contextlib import contextmanager
from pathlib import Path
from evoquant.market_archive import MarketArchive
if sys.argv[6]=='before':
    orig=MarketArchive._transaction
    @contextmanager
    def wrapped(self, **kw):
        with orig(self, **kw) as c:
            yield c
            os._exit(73)
    MarketArchive._transaction=wrapped
MarketArchive(Path(sys.argv[1])).append(sys.argv[2],sys.argv[3],Path(sys.argv[4]).read_bytes(),Path(sys.argv[5]).read_bytes())
os._exit(74)
"""
    env={**os.environ,"PYTHONPATH":str(ROOT/"src")}
    for mode,code in (("before",73),("after",74)):
        proc=subprocess.run([sys.executable,"-c",script,str(h.path),d,t,str(rp),str(bp),mode],env=env,check=False)
        assert proc.returncode==code
        if mode=="before":
            assert a.MarketArchive(h.path).status()==start
    saved=a.MarketArchive(h.path).status()
    assert saved["capture_count"]==2
    assert h.append(*days[1])["replayed"] and h.status()==saved


def test_cli_native_append_export_scan(tmp_path,capsys):
    h,cfg,_,_,days=setup(tmp_path)
    for day in days[:-1]:
        h.append(*day)
    d,t,r,b=days[-1]
    rp,bp,cal,out=[tmp_path/p for p in ("roster.csv","bars.csv","calendar.json","report.json")]
    rp.write_bytes(r);bp.write_bytes(b);cal.write_bytes(encoded(cfg["sessions"]))
    base=["market-archive"]
    assert main(base+["append","--db",str(h.path),"--session",d,"--captured-at",t,"--roster",str(rp),"--bars",str(bp)])==0
    assert main(base+["scan","--db",str(h.path),"--calendar",str(cal),"--as-of",cfg["as_of"],"--out",str(out)])==0
    assert json.loads(out.read_bytes())==h.scan(cfg["sessions"],cfg["as_of"])
    assert "ranked" in capsys.readouterr().out


def vendor_sample(day):
    from evoquant.market_ingest import MAPPING

    fields=("日期","股票代码","今开","最高","最低","收盘","成交量","成交额","涨停价","发布UTC","无关备注")
    mapping={"schema":MAPPING,"columns":dict(zip(s.BARS,fields[:-1],strict=True)),
             "volume_unit":"lots100","amount_unit":"thousand_yuan"}
    values=[[day,"sh600001","10","10.9","9.8","10.5","123.45","1.234e3","11",day+"T07:30:00Z","备注"],
            [day,"600002","-","-","-","-","0","0","",day+"T07:30:00Z","缺失"]]
    return fields,values,mapping


def test_vendor_decimal_units_missing_evidence_and_replay(tmp_path):
    from evoquant.market_ingest import normalize
    from evoquant.report import digest

    h,cfg,_,_,days=setup(tmp_path)
    d,t,r,_=days[0]
    fields,values,mapping=vendor_sample(d)
    source=raw(fields,values)
    canonical,evidence=normalize(d,source,mapping)
    assert rows(canonical)==[[d,"600001","10","10.9","9.8","10.5","12345","1234000","11",d+"T07:30:00Z"]]
    assert evidence["vendor_sha256"]==digest(source)
    assert evidence["skipped_missing_quotes"]==1
    result=h.append_vendor(d,t,r,source,mapping)
    assert result["coverage"]["observed"]==1
    assert result["source_evidence"]==evidence
    assert h.status()["sessions"][d]["source_evidence"]==evidence
    assert h.append_vendor(d,t,r,source,mapping)["replayed"]
    values[0][-1]="改了无关的原始列"
    with pytest.raises(ValueError,match="conflicting"):
        h.append_vendor(d,t,r,raw(fields,values),mapping)
    assert h.status()["capture_count"]==1
    assert cfg["dataset_kind"]=="sample"


@pytest.mark.parametrize("kind",["date","duplicate","exchange","mapping","undated","volume"])
def test_vendor_invalid_and_no_timestamp_reject(kind):
    from evoquant.market_ingest import normalize

    day="2026-12-29"
    fields,values,mapping=vendor_sample(day)
    if kind=="date":
        values[0][0]="2026-12-28"
    elif kind=="duplicate":
        values.append(values[0])
    elif kind=="exchange":
        values[0][1]="sz600001"
    elif kind=="mapping":
        mapping["volume_unit"]="unknown"
    elif kind=="undated":
        values[0][-2]=""
    elif kind=="volume":
        values[0][6]="123.451"
    with pytest.raises(ValueError):
        normalize(day,raw(fields,values),mapping)
