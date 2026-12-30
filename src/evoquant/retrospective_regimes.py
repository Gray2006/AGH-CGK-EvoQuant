"""Fixed strategy family calibrated on one historical sample year, then frozen."""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path
from statistics import median, pstdev

from . import market_rank_audit as ra
from . import market_scan as ms
from . import retrospective_mainboard as retro
from .report import digest, encoded

INPUT="evoquant.retrospective-regimes-input/1"
REPORT="evoquant.retrospective-regimes/1"
BASELINES=("trend5","trend20","sample_relative_volume","cash")
CANDIDATES=("pullback","risk_adjusted","regime")
SLOTS=3
FIXED_SYMBOLS=tuple(sorted(("600783","600830","600480","600355","600685","601788",
                            "002373","002906","002146","002353","002258","002911")))
FIXED_CALENDAR_SHA={"development":"a4e743596921e56dfe61ef018e2089c287dffd23547da5662e3701701e00b0eb",
                    "evaluation":"39b2799a2e46c14f64938cb00d6ac51873809c9a8f9ac70158ef5c59e94aa09d"}


def load(path):
    path=Path(path)
    spec=json.loads(ms._read(path,65536),object_pairs_hook=ra._unique)
    ms._fields(spec,("schema","development_manifest","development_sha256","evaluation_manifest","evaluation_sha256"))
    if spec["schema"]!=INPUT:
        raise ValueError("invalid retrospective study manifest")
    panels={}
    for role,year in (("development","2024"),("evaluation","2025")):
        name,sha=spec[f"{role}_manifest"],spec[f"{role}_sha256"]
        if (not isinstance(name,str) or Path(name).name!=name or not name.endswith(".json")
                or not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha)):
            raise ValueError("same-directory hashed study input required")
        p=path.parent/name
        if p.is_symlink() or p.resolve().parent!=path.parent.resolve() or digest(ms._read(p,65536))!=sha:
            raise ValueError("study submanifest hash differs")
        cfg,bars=retro.load(p)
        if not all(d.startswith(year+"-") for d in cfg["calendar"]):
            raise ValueError("fixed 2024 development and 2025 new evaluation required")
        if cfg["dataset_kind"]=="retrospective_public_sample" and (tuple(cfg["symbols"])!=FIXED_SYMBOLS
                or digest(encoded(cfg["calendar"]))!=FIXED_CALENDAR_SHA[role]):
            raise ValueError("fixed predeclared real symbols or calendar differs")
        panels[role]=(cfg,bars)
    a,b=(panels[r][0] for r in ("development","evaluation"))
    if (a["symbols"]!=b["symbols"] or len(a["symbols"])<4 or a["dataset_kind"]!=b["dataset_kind"]
            or a["source"]!=b["source"] or a["revision"]!=b["revision"]):
        raise ValueError("same fixed sample and source revision required")
    return spec,panels


def rank(cfg,bars,i,arms):
    days=cfg["calendar"]
    ret={}
    for s in cfg["symbols"]:
        h=[bars[d].get(s) for d in days[i-20:i+1]]
        if any(b is None for b in h) or not all(retro.band(b,a) for a,b in pairwise(h)):
            continue
        five=float(h[-1].close/h[-6].close-1)
        twenty=float(h[-1].close/h[0].close-1)
        vol=float(h[-1].volume/median(b.volume for b in h[:-1]))
        volatility=pstdev(float(b.close/a.close-1) for a,b in pairwise(h))
        ret[s]=(five,twenty,vol,volatility)
    qualified=len(ret)*4>=len(cfg["symbols"])*3
    breadth=sum(x[1]>0 for x in ret.values())/len(ret) if ret else None
    med=median(x[0] for x in ret.values()) if ret else None
    scores={k:{} for k in arms}
    if qualified:
        for s,(five,twenty,vol,volatility) in ret.items():
            value={"trend5":five,"trend20":twenty,
                   "sample_relative_volume":twenty+.25*(five-med)+.01*math.tanh(math.log(vol)),
                   "pullback":-five if twenty>0 and five<0 else 0.,
                   "risk_adjusted":twenty/max(volatility,.01) if breadth>=.5 else 0.,
                   "regime":twenty if breadth>=.6 else (-five if breadth>.4 and twenty>0 and five<0 else 0.),
                   "cash":0.}
            for k in arms:
                if value[k]>0:
                    scores[k][s]=value[k]
    result={}
    for k,sc in scores.items():
        ordered=sorted(sc.items(),key=lambda x:(-x[1],x[0]))
        result[k]={"ranking_sha256":digest(encoded(ordered)),"selected":[s for s,_ in ordered[:SLOTS]],
                   "qualified":qualified,"eligible_symbols":len(ret),"breadth":breadth}
    return result


def period(cfg,bars,arms):
    days=cfg["calendar"]
    frozen=[(i,rank(cfg,bars,i,arms)) for i in range(20,len(days)-2,2)]
    result={k:{} for k in arms}
    for arm in arms:
        for mult in (1,2):
            rows=[]
            for i,ranking in frozen:
                r=ranking[arm]
                if not r["qualified"] and arm!="cash":
                    slots=[{"symbol":None,"status":"unresolved","reason":"decision_coverage_unknown","net_pnl":None}
                           for _ in range(SLOTS)]
                else:
                    symbols=r["selected"]+[None]*(SLOTS-len(r["selected"]))
                    slots=[retro._slot(s,days[i],days[i+1],days[i+2],bars,mult) for s in symbols]
                rows.append({"signal":days[i],"entry":days[i+1],"exit":days[i+2],"rank":r,"slots":slots})
            items=[s for r in rows for s in r["slots"]]
            m=retro.summarize(items)
            complete=[r for r in rows if all(s["net_pnl"] is not None for s in r["slots"])]
            closed_cash=sum(s["status"]=="cash" and s["symbol"] is None for s in items)
            n=len(rows)
            m.update(dates=n,qualified_dates=sum(r["rank"]["qualified"] for r in rows),
                     qualified_fraction=sum(r["rank"]["qualified"] for r in rows)/n if n else 0.,
                     complete_cohorts=len(complete),intentional_cash=closed_cash,
                     no_fill=sum(s["status"]=="cash" and s["symbol"] is not None for s in items))
            # Existing mean_all_net_fraction is slot-normalized; a partial cohort
            # remains unresolved even when known sibling slots had profits.
            gains=sum((D(s["net_pnl"]) for s in items if s["status"]=="closed" and D(s["net_pnl"])>0),D(0))
            losses=sum((-D(s["net_pnl"]) for s in items if s["status"]=="closed" and D(s["net_pnl"])<0),D(0))
            m["profit_factor"]=str(gains/losses) if losses else None
            result[arm][str(mult)]={"summary":m,"records":rows}
    return result


def gate(candidate,baselines):
    for c in ("1","2"):
        x=candidate[c]["summary"]
        bs=[v[c]["summary"] for k,v in baselines.items() if k!="cash"]
        cmp=[b["mean_all_net_fraction"] for b in bs]
        if (x["dates"]<24 or x["qualified_fraction"]<.95 or x["closed"]<30
                or x["closed_win_rate"]<.5 or x["unresolved"] or x["mean_all_net_fraction"] is None
                or any(v is None for v in cmp) or x["mean_all_net_fraction"]<=0
                or x["mean_all_net_fraction"]<max(cmp)
                or x["planned_win_lower"]<max(b["planned_win_upper"] for b in bs)):
            return False
    x=candidate["2"]["summary"]
    bs=[v["2"]["summary"] for k,v in baselines.items() if k!="cash"]
    return (x["mean_all_net_fraction"]>max(b["mean_all_net_fraction"] for b in bs)
            or x["planned_win_lower"]>max(b["planned_win_upper"] for b in bs))


def evaluate(spec,panels):
    cfg,bars=panels["development"]
    first=period(cfg,bars,(*BASELINES,*CANDIDATES))
    baselines={k:first[k] for k in BASELINES}
    eligible=[k for k in CANDIDATES if gate(first[k],baselines)]
    chosen=min(eligible,key=lambda k:(-min(v["summary"]["mean_all_net_fraction"] for v in first[k].values()),
                                      -first[k]["2"]["summary"]["planned_win_lower"],k)) if eligible else None
    cfg2,bars2=panels["evaluation"]
    # Holdout computes only frozen candidate and fixed unchanged comparators.
    second=period(cfg2,bars2,(*BASELINES,chosen) if chosen else BASELINES)
    passed=bool(chosen and gate(second[chosen],{k:second[k] for k in BASELINES}))
    return {"schema":REPORT,"manifest_sha256":digest(encoded(spec)),"dataset_kind":cfg["dataset_kind"],
            "symbols":cfg["symbols"],"source":cfg["source"],"audits":{"development":retro.audit(cfg,bars),
            "evaluation":retro.audit(cfg2,bars2)},"development_eligible":eligible,"frozen_candidate":chosen,
            "evaluation_descriptive_gate":passed,"outputs":{"development":first,"evaluation":second},
            "historical_availability_certified":False,"automatic_promotion":False,"live_eligible":False,
            "warning":"Fixed non-PIT retrospective cohorts, not full market or actual trades, not compound wealth."}


def configure_parser(p):
    p.add_argument("--manifest",type=Path,required=True)
    out=p.add_mutually_exclusive_group(required=True)
    out.add_argument("--out",type=Path)
    out.add_argument("--verify",type=Path)


def run_cli(args):
    result=evaluate(*load(args.manifest))
    raw=encoded(result)
    if args.verify:
        if raw!=ms._read(args.verify,64<<20):
            raise ValueError("regime study report mismatch")
        print("VERIFIED")
    else:
        with args.out.open("xb") as file:
            file.write(raw)
