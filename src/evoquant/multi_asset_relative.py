"""Fixed-window, shared-capital, fractional research proxy; not live execution."""
from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from statistics import median

from . import liquidity_flow as lf
from . import spot_teacher_replay as st
from .market_rank_audit import _unique
from .report import encoded

INPUT = "evoquant.multi-asset-relative-input/1"
REPORT = "evoquant.multi-asset-relative/1"
REPLAY = "evoquant.multi-asset-relative-replay/1"
HEADER = ("date","open","high","low","close","base_volume","quote_volume","swap_count")
MODELS = ("own_direct","full_direct","equal_student","adaptive_student")
BASELINES = ("relative_momentum","equal_cohort","cash")
ASSETS = ("AAVE","LINK")
POOLS = {"AAVE":"0xdceaf5d0E5E0dB9596A47C0c4120654e80B1d706",
         "LINK":"0xFAD57d2039C21811C8F2B5D5B65308aa99D31559"}
DIM = 21
PERIODS = lf.PERIODS
THRESHOLDS = lf.THRESHOLDS


@dataclass(frozen=True)
class Bar:
    day: date
    opening: D
    closing: D
    quote_volume: D


def parse(raw, *, require_complete=True):
    if len(raw) > 8 << 20:
        raise ValueError("panel too large")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ()) != HEADER:
        raise ValueError("invalid multi-asset daily header")
    rows = []
    for r in reader:
        if None in r or any(not v for v in r.values()) or len(rows) >= 1035:
            raise ValueError("invalid bounded daily observation")
        d = date.fromisoformat(r["date"])
        if (str(d)!=r["date"] or not date(2024,1,1)<=d<=date(2026,10,31)
                or (rows and d<=rows[-1].day)):
            raise ValueError("out-of-period, duplicate or reordered daily data")
        if require_complete and rows and d-rows[-1].day!=timedelta(days=1):
            raise ValueError("non-contiguous daily data")
        o,h,l,c,bv,qv = (lf._decimal(r[k]) for k in HEADER[1:7])
        if not (0 < l <= min(o,c) <= max(o,c) <= h and bv>0 and qv>0
                and lf._count(r["swap_count"])>0):
            raise ValueError("invalid observed market bar")
        rows.append(Bar(d,o,c,qv))
    if require_complete and len(rows)!=1035:
        raise ValueError("all predeclared daily observations required")
    return tuple(rows)


def load_manifest(path, *, require_complete=True):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
        raise ValueError("bounded local manifest required")
    spec = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    if (not isinstance(spec,dict) or set(spec)!={"schema","dataset_kind","source_url","license","assets","source_notes"}
            or spec["schema"]!=INPUT or spec["dataset_kind"] not in ("synthetic","declared_real")
            or (spec["dataset_kind"]=="declared_real" and (spec["source_url"]!="https://doi.org/10.5281/zenodo.24342126"
                or spec["license"]!="CC BY 4.0"))
            or (spec["dataset_kind"]=="synthetic" and (spec["source_url"]!="synthetic" or spec["license"]!="not applicable")) or not isinstance(spec["source_notes"],str)
            or not spec["source_notes"].strip() or not isinstance(spec["assets"],dict)
            or tuple(sorted(spec["assets"]))!=ASSETS):
        raise ValueError("use exact predeclared new pool universe")
    panel = {}
    seen = []
    for symbol in ASSETS:
        asset = spec["assets"][symbol]
        if (not isinstance(asset,dict) or set(asset)!={"file","sha256","pool"}
                or not isinstance(asset["pool"],str) or not asset["pool"].strip()
                or (spec["dataset_kind"]=="declared_real" and asset["pool"]!=POOLS[symbol])):
            raise ValueError("missing explicit pool provenance")
        rows = parse(lf._local_file(path.parent.resolve(),asset["file"],asset["sha256"]), require_complete=require_complete)
        from decimal import localcontext

        with localcontext() as ctx:
            ctx.prec = 200
            if any(rows and old and len(rows)==len(old) and all(r.day==prior.day and r.opening*old[0].opening == prior.opening*rows[0].opening
                           and r.closing*old[0].opening == prior.closing*rows[0].opening
                           for r,prior in zip(rows,old,strict=True)) for old in seen):
                raise ValueError("duplicate economic path")
        seen.append(rows)
        panel[symbol] = rows
    bounds = {"train":(0,366),"calibration":(366,731),"holdout":(731,1035)}
    return spec,panel,bounds


def audit_manifest(path):
    spec,panel,_=load_manifest(path,require_complete=False)
    out=[]
    for symbol,rows in panel.items():
        seen={r.day for r in rows}
        for role,start,end in PERIODS:
            a,b=date.fromisoformat(start),date.fromisoformat(end)
            expected={a+timedelta(days=i) for i in range((b-a).days+1)}
            gap=sorted(expected-seen)
            out.append({"symbol":symbol,"role":role,"expected":len(expected),"observed":len(expected)-len(gap),
                        "missing_dates":[str(d) for d in gap],"complete":not gap})
    return {"schema":"evoquant.multi-asset-relative-coverage/1","dataset_kind":spec["dataset_kind"],
            "manifest":spec,"periods":out,"eligible":all(p["complete"] for p in out),
            "filled_days":0,"model_scores_computed":False,"live_eligible":False}


def features(panel,i):
    if i<21:
        raise ValueError("need causal warmup")
    names = sorted(panel)
    def ret(s,n):
        return float(panel[s][i].closing/panel[s][i-n].closing-1)
    r5 = {s:ret(s,5) for s in names}
    r20 = {s:ret(s,20) for s in names}
    m5,m20 = median(r5.values()),median(r20.values())
    turnovers = {
        s:lf._relative(panel[s][i].quote_volume,[x.quote_volume for x in panel[s][i-20:i]])
        for s in names
    }
    out = {}
    for symbol in names:
        own = st.features([r.closing for r in panel[symbol][i-21:i+1]]).ranks
        # Midrank for ties; results invariant to mapping order.
        rank = sum((v<r5[symbol])+.5*(v==r5[symbol]) for v in r5.values())/len(names)
        extra = (math.tanh((r5[symbol]-m5)/.08),math.tanh((r20[symbol]-m20)/.15),
                 math.tanh(m5/.08),math.tanh(m20/.15),
                 2*sum(v>0 for v in r5.values())/len(names)-1,
                 2*sum(v>0 for v in r20.values())/len(names)-1,
                 2*rank-1,median(turnovers.values()))
        out[symbol] = tuple(2*x-1 for x in own)+extra
    return out


def _cost(mult):
    return D(30*mult)/10000,D(10*mult)/10000,D(mult)


def label(panel,s,i):
    fee,slip,fixed = _cost(2)
    entry,exit = panel[s][i+1].opening,panel[s][i+6].opening
    return max(-.2,min(.2,float((exit*(1-slip)*(1-fee)/(entry*(1+slip)*(1+fee)))*(1-fixed/D(5000))-fixed/D(5000)-1)))


def validate(model,arm):
    n = 13 if arm=="own_direct" else DIM
    if (not isinstance(model,dict) or set(model)!={"weights","intercept"}
            or not isinstance(model["weights"],list) or len(model["weights"])!=n
            or any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>10
                   for x in [*model["weights"],model["intercept"]])):
        raise ValueError("invalid frozen model")


def select(panel,i,arm,model,threshold):
    names=sorted(panel)
    if arm=="cash" or (arm in MODELS and threshold is None):
        return ()
    if arm=="equal_cohort":
        return tuple(names)
    if arm=="relative_momentum":
        scores={s:float(panel[s][i].closing/panel[s][i-5].closing-1) for s in names
                if panel[s][i].closing>panel[s][i-20].closing}
        cutoff=0.
    else:
        validate(model,arm)
        scores={s:round(model["intercept"]+sum(a*b for a,b in zip(model["weights"],v[:len(model["weights"])],strict=True)),12)
                for s,v in features(panel,i).items()}
        cutoff=threshold
    candidates=[s for s,p in scores.items() if p>cutoff]
    return (min(candidates,key=lambda s:(-scores[s],s)),) if candidates else ()


def evaluate(panel,bounds,role,arm,model=None,threshold=None):
    if arm not in (*MODELS,*BASELINES) or role not in ("calibration","holdout"):
        raise ValueError("unknown arm or stage")
    if arm in MODELS:
        validate(model,arm)
        if threshold is not None and (type(threshold) not in (int,float) or threshold not in THRESHOLDS):
            raise ValueError("invalid frozen threshold")
    a,b=bounds[role]
    dates=panel[min(panel)]
    decisions=[(i,select(panel,i,arm,model,threshold)) for i in range(a,b-6,5)]
    outputs={}
    for name,mult in (("base",1),("double",2)):
        fee,slip,fixed=_cost(mult)
        equity=peak=D(10000)
        drawdown=D(0)
        cycles=[]
        marks=[]
        gains=losses=D(0)
        wins=loss_count=exposures=0
        def mark(day,value,phase,marks=marks):
            nonlocal peak,drawdown
            peak=max(peak,value)
            drawdown=max(drawdown,(peak-value)/peak)
            marks.append({"date":str(day),"equity":str(value),"phase":phase})
        cursor=a
        for i,selected in decisions:
            for k in range(cursor,i+1):
                mark(dates[k].day,equity,"cash_close")
            if not selected or equity/2/len(selected)<=fixed:
                cursor=i+1
                continue
            exposure=equity/2
            budget=exposure/len(selected)
            cash=equity-exposure
            quantities={}
            for s in selected:
                entry=panel[s][i+1].opening*(1+slip)
                quantities[s]=(budget-fixed)/(entry*(1+fee))
            for j in range(i+1,i+6):
                mark(dates[j].day,cash+sum((q*panel[s][j].closing for s,q in quantities.items()),D(0)),"close")
            for s,q in quantities.items():
                proceeds=q*panel[s][i+6].opening*(1-slip)*(1-fee)-fixed
                pnl=proceeds-budget
                gains+=max(D(0),pnl)
                losses+=max(D(0),-pnl)
                wins+=pnl>0
                loss_count+=pnl<0
                cash+=proceeds
                cycles.append({"signal":str(dates[i].day),"entry":str(dates[i+1].day),
                               "exit":str(dates[i+6].day),"symbol":s,"budget":str(budget),"net_pnl":str(pnl)})
            equity=cash
            exposures+=1
            mark(dates[i+6].day,equity,"exit_open")
            cursor=i+6
        for k in range(cursor,b):
            mark(dates[k].day,equity,"cash_close")
        count=len(cycles)
        outputs[name]={"net_return":str(equity/D(10000)-1),"max_drawdown":str(drawdown),
                       "closed_cycles":count,"wins":wins,"losses":loss_count,"break_even":count-wins-loss_count,
                       "win_rate":wins/count if count else None,
                       "gross_gains":str(gains),"gross_losses":str(losses),
                       "profit_factor":str(gains/losses) if losses else None,
                       "payoff_ratio":str((gains/wins)/(losses/loss_count)) if wins and loss_count and losses else None,
                       "active_cohorts":exposures,"planned_cohorts":len(decisions),
                       "cycles":cycles,"marks":marks}
    return outputs


def gate(result):
    return all(D(x["net_return"])>0 and D(x["max_drawdown"])<=D(".2")
               and x["closed_cycles"]>=8 and x["win_rate"]>=.5 for x in result.values())


def calibrate(panel,bounds,models):
    thresholds={}
    trials={}
    for arm in MODELS:
        rows=[]
        for t in THRESHOLDS:
            r=evaluate(panel,bounds,"calibration",arm,models[arm],t)
            rows.append({"threshold":t,"eligible":gate(r),"worst_net":str(min(D(x["net_return"]) for x in r.values())),
                         "worst_dd":str(max(D(x["max_drawdown"]) for x in r.values())),
                         "costs":{k:{a:b for a,b in v.items() if a not in ("cycles","marks")} for k,v in r.items()}})
        eligible=[x for x in rows if x["eligible"]]
        chosen=max(eligible,key=lambda x:(D(x["worst_net"]),-D(x["worst_dd"]),x["threshold"])) if eligible else None
        thresholds[arm]=chosen["threshold"] if chosen else None
        trials[arm]=rows
    return thresholds,trials


def frozen_outputs(panel,bounds,models,thresholds):
    return {role:{arm:evaluate(panel,bounds,role,arm,models.get(arm),thresholds.get(arm))
                  for arm in (*MODELS,*BASELINES)} for role in ("calibration","holdout")}


def replay(manifest,report):
    spec,panel,bounds=load_manifest(manifest)
    if (not isinstance(report,dict) or report.get("schema")!=REPORT or report.get("manifest")!=spec
            or not isinstance(report.get("models"),dict) or set(report["models"])!=set(MODELS)):
        raise ValueError("invalid frozen report binding")
    thresholds,trials=calibrate(panel,bounds,report["models"])
    results=frozen_outputs(panel,bounds,report["models"],thresholds)
    if (report.get("thresholds")!=thresholds or report.get("trials")!=trials or report.get("outputs")!=results):
        raise ValueError("frozen proxy replay differs")
    return {"schema":REPLAY,"source":spec["source_url"],"dataset_kind":spec["dataset_kind"],"symbols":list(ASSETS),
            "outputs":results,"thresholds":thresholds,"training_reverified":False,
            "automatic_promotion":False,"live_eligible":False}


def read_report(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>64<<20:
        raise ValueError("bounded frozen report required")
    return json.loads(path.read_bytes(),object_pairs_hook=_unique)


def configure_audit(p):
    p.add_argument("--manifest",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)


def configure_parser(p):
    p.add_argument("--manifest",type=Path,required=True)
    p.add_argument("--report",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)


def run_cli(args):
    result = (audit_manifest(args.manifest) if args.action=="multi-asset-relative-audit"
              else replay(args.manifest, read_report(args.report)))
    with args.out.open("xb") as file:
        file.write(encoded(result))
