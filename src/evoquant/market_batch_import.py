"""Local permission-declared daily batch audit and atomic new archive creation."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import market_archive as ma
from . import market_rank_audit as ra
from . import market_scan as ms
from .report import digest, encoded

INPUT="evoquant.market-batch-input/1"
AUDIT="evoquant.market-batch-audit/1"
RESULT="evoquant.market-batch-import/1"
MAX_BYTES=160<<20


def _local_file(folder,name,sha):
    if (type(name) is not str or Path(name).name!=name or not name.endswith(".csv")
            or type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}",sha)):
        raise ValueError("same-directory named CSV and SHA required")
    p=folder/name
    if p.is_symlink() or p.resolve().parent!=folder:
        raise ValueError("source path must be a regular local file")
    raw=ms._read(p,ma.MAX_DAY_BYTES)
    if digest(raw)!=sha:
        raise ValueError("source CSV hash differs")
    return raw


def _prepare(path):
    path=Path(path)
    raw=ms._read(path,1<<20)
    obj=json.loads(raw,object_pairs_hook=ra._unique)
    ms._fields(obj,("schema","dataset_kind","scope","source","roster_source","authorization",
                    "calendar_source","as_of","calendar","captures"))
    if obj["schema"]!=INPUT:
        raise ValueError("unsupported batch contract")
    kind=obj["dataset_kind"]
    cfg=ma._config(kind,obj["scope"],obj["source"],obj["roster_source"])
    if obj["authorization"]!=("synthetic_fixture" if kind=="synthetic" else "owner_declared_local_research_authorized"):
        raise ValueError("explicit source rights assertion required before import")
    if type(obj["calendar_source"]) is not str or not obj["calendar_source"].strip() or len(obj["calendar_source"])>300:
        raise ValueError("independent declared calendar source required")
    as_of=ms._stamp(obj["as_of"])
    days=obj["calendar"]
    if (not isinstance(days,list) or not 11<=len(days)<=ma.MAX_DAYS
            or days!=sorted({ms._day(d) for d in days})):
        raise ValueError("11..366 unique declared calendar sessions required")
    if any(ms._stamp(d+"T07:00:00Z")>as_of for d in days):
        raise ValueError("unclosed future session in calendar")
    records=obj["captures"]
    if not isinstance(records,list) or len(records)>len(days):
        raise ValueError("invalid bounded captures list")
    observed={}
    used=set()
    size=0
    prepared=[]
    for r in records:
        ms._fields(r,("session","captured_at","roster_file","roster_sha256","bars_file","bars_sha256"))
        d=ms._day(r["session"])
        if d not in days or d in observed or ms._stamp(r["captured_at"])>as_of:
            raise ValueError("duplicate, out-of-calendar or future capture")
        if used.intersection((r["roster_file"],r["bars_file"])) or r["roster_file"]==r["bars_file"]:
            raise ValueError("reused source file")
        used.update((r["roster_file"],r["bars_file"]))
        roster=_local_file(path.parent.resolve(),r["roster_file"],r["roster_sha256"])
        bars=_local_file(path.parent.resolve(),r["bars_file"],r["bars_sha256"])
        size+=len(roster)+len(bars)
        if size>MAX_BYTES:
            raise ValueError("aggregate batch exceeds 160 MiB")
        coverage=ma._validate_day(cfg,d,r["captured_at"],roster,bars)
        observed[d]={"session":d,**coverage,"roster_sha256":r["roster_sha256"],"bars_sha256":r["bars_sha256"]}
        prepared.append((d,r["captured_at"],roster,bars,{"kind":"canonical_csv"}))
    prepared.sort(key=lambda x:x[0])
    rows=[observed.get(d,{"session":d,"missing_capture":True}) for d in days]
    missing=[d for d in days if d not in observed]
    minimum=1000 if cfg["scope"]=="mainboard" else 3000
    qualified=[d for d,r in observed.items() if r["expected"]>0 and r["observed"]/r["expected"]>=.95
               and (kind!="declared_full" or r["expected"]>=minimum)]
    windows=[]
    for i in range(0,len(days),ms.MAX_SESSIONS):
        block=days[i:i+ms.MAX_SESSIONS]
        windows.append({"start":block[0],"end":block[-1],"sessions":block,
                        "complete_capture":all(d in observed for d in block),
                        "daily_coverage_threshold_met":all(d in qualified for d in block),
                        "scan_length_eligible":len(block)>=11})
    audit={"schema":AUDIT,"manifest_sha256":digest(raw),"config":cfg,"authorization_asserted":obj["authorization"],
           "authorization_independently_verified":False,"calendar_source":obj["calendar_source"],"as_of":obj["as_of"],
           "expected_sessions":len(days),"captured_sessions":len(observed),"missing_sessions":missing,
           "daily_coverage":rows,"qualified_daily_sessions":sorted(qualified),"complete_calendar":not missing,
           "declared_daily_coverage_threshold_met":kind=="declared_full" and not missing and len(qualified)==len(days),
           "independently_certified_market_coverage":False,"nonoverlapping_window_plan":windows,
           "filled_sessions":0,"model_scores_computed":False,"live_eligible":False}
    return cfg,prepared,audit


def audit_batch(path):
    return _prepare(path)[2]


def import_new(path,target):
    cfg,prepared,audit=_prepare(path)
    if not audit["complete_calendar"]:
        raise ValueError("missing daily captures: audit and repair source first; import refused")
    target=Path(target)
    if target.exists() or target.is_symlink():
        raise FileExistsError("archive destination already exists")
    if not target.parent.is_dir():
        raise ValueError("existing destination parent required")
    # Same-directory temporary DB, publish atomically and exclusively. The
    # filesystem must support hard links; do not silently fall back to overwrite.
    with TemporaryDirectory(prefix=".market-import-",dir=target.parent) as tmp:
        temp=Path(tmp)/"archive.sqlite3"
        archive=ma.MarketArchive.create(temp,kind=cfg["dataset_kind"],scope=cfg["scope"],
            source=cfg["source"],roster_source=cfg["roster_source"])
        receipt=archive.append_batch(prepared)
        status=archive.status()
        if status["head_sha256"]!=receipt["head_sha256"] or status["capture_count"]!=len(prepared):
            raise ValueError("archive chain did not verify")
        os.link(temp,target)
    return {"schema":RESULT,"audit":audit,"capture_count":receipt["capture_count"],
            "head_sha256":receipt["head_sha256"],"archive_verified":True,"model_scores_computed":False,
            "automatic_promotion":False,"live_eligible":False}


def configure_parser(p):
    p.add_argument("--manifest",type=Path,required=True)
    p.add_argument("--archive",type=Path)
    p.add_argument("--out",type=Path,required=True)


def run_cli(args):
    if args.out.exists() or args.out.is_symlink():
        raise FileExistsError("audit report destination exists")
    result=import_new(args.manifest,args.archive) if args.archive else audit_batch(args.manifest)
    with args.out.open("xb") as file:
        file.write(encoded(result))
