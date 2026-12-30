from copy import deepcopy

import pytest
from test_ashare_selection import fixture
from test_market_scan import raw, rows

from evoquant import market_archive as ma
from evoquant import market_batch_import as bi
from evoquant import market_scan as ms
from evoquant.report import digest, encoded


def bundle(folder,n=22):
    cfg,r,b=fixture(n=n,count=12)
    roster,bars=rows(r),rows(b)
    captures=[]
    for d in cfg["sessions"]:
        rf,bf=f"roster-{d}.csv",f"bars-{d}.csv"
        rb=raw(ms.ROSTER,[row for row in roster if row[0]==d])
        bb=raw(ms.BARS,[row for row in bars if row[0]==d])
        (folder/rf).write_bytes(rb)
        (folder/bf).write_bytes(bb)
        captures.append({"session":d,"captured_at":d+"T09:00:00Z","roster_file":rf,"roster_sha256":digest(rb),
                         "bars_file":bf,"bars_sha256":digest(bb)})
    obj={"schema":bi.INPUT,"dataset_kind":"synthetic","scope":"mainboard","source":"synthetic local",
         "roster_source":"synthetic roster","authorization":"synthetic_fixture","calendar_source":"synthetic calendar",
         "as_of":cfg["as_of"],"calendar":cfg["sessions"],"captures":captures}
    path=folder/"bundle.json"
    path.write_bytes(encoded(obj))
    return path,obj


def test_audit_and_batch_atomic_new_archive(tmp_path):
    p,obj=bundle(tmp_path)
    audit=bi.audit_batch(p)
    assert audit["complete_calendar"] and not audit["independently_certified_market_coverage"]
    assert audit["captured_sessions"]==22 and audit["filled_sessions"]==0
    assert len(audit["nonoverlapping_window_plan"])==1
    target=tmp_path/"history.sqlite3"
    result=bi.import_new(p,target)
    archive=ma.MarketArchive(target)
    assert result["archive_verified"]
    assert result["head_sha256"]==archive.status()["head_sha256"]
    assert result["capture_count"]==22
    m,r,b=archive.inputs(obj["calendar"],obj["as_of"])
    report=ms.scan(m,r,b)
    assert report["session"]==obj["calendar"][-1]
    sha=digest(target.read_bytes())
    with pytest.raises(FileExistsError):
        bi.import_new(p,target)
    assert digest(target.read_bytes())==sha


def test_missing_day_audits_without_fill_and_blocks_import(tmp_path):
    p,obj=bundle(tmp_path)
    omitted=obj["captures"].pop(3)["session"]
    p.write_bytes(encoded(obj))
    a=bi.audit_batch(p)
    assert a["missing_sessions"]==[omitted] and not a["complete_calendar"]
    assert a["filled_sessions"]==0 and not a["model_scores_computed"]
    out=tmp_path/"no.sqlite"
    with pytest.raises(ValueError,match="missing daily"):
        bi.import_new(p,out)
    assert not out.exists()


def test_source_path_hash_and_authorization(tmp_path):
    p,obj=bundle(tmp_path)
    initial=deepcopy(obj)
    obj["authorization"]="unknown"
    p.write_bytes(encoded(obj))
    with pytest.raises(ValueError,match="source rights"):
        bi.audit_batch(p)
    obj=deepcopy(initial)
    obj["captures"][0]["bars_file"]="../outside.csv"
    p.write_bytes(encoded(obj))
    with pytest.raises(ValueError,match="same-directory"):
        bi.audit_batch(p)
    p.write_bytes(encoded(initial))
    f=tmp_path/initial["captures"][0]["bars_file"]
    f.write_bytes(f.read_bytes()+b"\n")
    with pytest.raises(ValueError,match="hash differs"):
        bi.audit_batch(p)


def test_batch_rollback_and_idempotent_retry(tmp_path):
    path,_=bundle(tmp_path)
    cfg,prepared,_=bi._prepare(path)
    a=ma.MarketArchive.create(tmp_path/"history.db",kind=cfg["dataset_kind"],scope=cfg["scope"],
                              source=cfg["source"],roster_source=cfg["roster_source"])
    a.append_batch(prepared[:2])
    old=a.status()
    d,c,r,b,e=prepared[4]
    with pytest.raises(ValueError):
        a.append_batch([prepared[3],(d,c,r,b+b"broken",e)])
    assert a.status()==old
    result=a.append_batch(prepared)
    assert result["capture_count"]==len(prepared)
    assert [r["replayed"] for r in result["captures"][:3]]==[True,True,False]
    same=a.append_batch(prepared)
    assert same["head_sha256"]==result["head_sha256"]
    assert all(r["replayed"] for r in same["captures"])


def test_cli_and_desktop(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2
    p,_=bundle(tmp_path)
    out=tmp_path/"audit.json"
    assert main(["market-batch-import","--manifest",str(p),"--out",str(out)])==0
    studio=Studio2(tmp_path/"work")
    for action in ("market-batch-audit","market-batch-import"):
        token=studio._tools._register_selection(action,"batch_manifest",p)["token"]
        result=studio.run_action(action,{"batch_manifest":token})
        assert result["ok"],result
        assert len(result["result"]["rows"])==23
    # Managed archive is a real verified SQLite database, not an HTML receipt.
    files=list((tmp_path/"work").rglob("*.sqlite3"))
    assert any(ma.MarketArchive(f).status()["capture_count"]==22 for f in files if "market-batch-import" in f.name)


def test_window_plan_no_overlap(tmp_path,monkeypatch):
    # The scanner accepts <=120 sessions; isolate planner mechanism at lower cap.
    p,obj=bundle(tmp_path,n=22)
    monkeypatch.setattr(ms,"MAX_SESSIONS",10)
    windows=bi.audit_batch(p)["nonoverlapping_window_plan"]
    assert [len(w["sessions"]) for w in windows]==[10,10,2]
    assert [d for w in windows for d in w["sessions"]]==obj["calendar"]


def test_long_history_windows_are_exact_archive_inputs(tmp_path):
    p,obj=bundle(tmp_path,n=245)
    out=tmp_path/"archive.sqlite3"
    result=bi.import_new(p,out)
    windows=result["audit"]["nonoverlapping_window_plan"]
    assert [len(w["sessions"]) for w in windows]==[120,120,5]
    assert not windows[-1]["scan_length_eligible"]
    archive=ma.MarketArchive(out)
    for w in windows[:2]:
        config,r,b=archive.inputs(w["sessions"],obj["as_of"])
        assert config["sessions"]==w["sessions"]
        assert {v[0] for v in rows(r)}==set(w["sessions"])
        assert {v[0] for v in rows(b)}==set(w["sessions"])
