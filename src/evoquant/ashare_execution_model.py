"""T+1 cost-aware conditional research heads, never a calibrated live fill forecast."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from decimal import Decimal as D
from pathlib import Path

from . import ashare_selection as AS
from . import market_rank_audit as ra
from . import market_scan as ms
from . import net_return_policy as nr
from . import ranked_cohort_replay as cr
from . import winrate_distillation as wd
from .report import digest, encoded

SCHEMA="evoquant.ashare-execution-model/1"
THRESHOLDS=(0.,.0025,.005,.01)
ARMS=("direct","joint","joint_diversified")
BASELINES=("heuristic","direct_zero")


def train(config, days, daily, coverage, next_two, roster, data):
    known=[]
    sampled=0
    unresolved=0
    for day in days:
        if not ra._qualified(config,coverage[day]):
            continue
        feats=sorted(daily[day],key=lambda f:hashlib.sha256(f"{day}:{f.symbol}".encode()).digest())[:128]
        sampled+=len(feats)
        for f in feats:
            out=cr._slot(f.symbol,day,*next_two[day],roster,data,2)
            if out["net_pnl"] is None:
                unresolved+=1
                continue
            known.append((day,f,out["status"]=="closed",float(out["net_pnl"])/float(cr.CAPITAL)))
    closed=[(d,f,y) for d,f,c,y in known if c]
    cash=len(known)-len(closed)
    wins=sum(y>0 for _,_,y in closed)
    losses=sum(y<0 for _,_,y in closed)
    dates=len({d for d,_,_,_ in known})
    stats={"sampled":sampled,"known":len(known),"unresolved":unresolved,
           "known_fraction":len(known)/sampled if sampled else 0.,"closed":len(closed),"cash":cash,
           "closed_wins":wins,"closed_losses":losses,"dates":dates}
    sufficient=(config["dataset_kind"]!="sample" and dates>=24 and stats["known_fraction"]>=.95
                and min(len(closed),cash,wins,losses)>=25)
    if not sufficient:
        return None,{**stats,"status":"insufficient_training_evidence"}
    models={
        "fill":wd._logistic([wd.Sample(d,f,float(c)) for d,f,c,_ in known]),
        "conditional_win":wd._logistic([wd.Sample(d,f,y) for d,f,y in closed]),
        "conditional_net":nr._fit([(f,y) for _,f,y in closed]),
        "direct_net":nr._fit([(f,y) for _,f,_,y in known]),
    }
    receipt=digest(encoded([(d,f.symbol,c,y) for d,f,c,y in known]))
    return models,{**stats,"status":"frozen_training_only","label_receipt_sha256":receipt,"models":models}


def _rank(features,models,arm,threshold,risk_symbols):
    records=[]
    for f in features:
        if arm=="heuristic":
            records.append((f.symbol,f.sector,ms._heuristic(f,"close_ge5"),None,None,None))
            continue
        if models is None:
            continue
        fit=wd._predict(models["fill"],f)
        win=wd._predict(models["conditional_win"],f)
        net=nr._predict(models["conditional_net"],f)
        score=nr._predict(models["direct_net"],f) if arm in ("direct","direct_zero") else fit*net
        if score<=threshold or (arm in ("joint","joint_diversified") and win<.5):
            continue
        if arm=="joint_diversified" and f.symbol not in risk_symbols:
            continue
        records.append((f.symbol,f.sector,score,fit,win,net))
    records.sort(key=lambda r:(-r[2],r[0]))
    selected=[]
    sector=Counter()
    for symbol,group,score,fit,win,net in records:
        if arm=="joint_diversified" and sector[group]>=2:
            continue
        sector[group]+=1
        selected.append({"symbol":symbol,"sector":group,"score":score,"fill_score_uncalibrated":fit,
                         "conditional_win_score_uncalibrated":win,"conditional_net_estimate":net})
        if len(selected)==ra.TOP:
            break
    return {"ranking_sha256":digest(encoded(records)),"eligible":len(records),"selected":selected,
            "intentional_cash":ra.TOP-len(selected),"sectors":dict(sorted(sector.items()))}


def _safe_symbols(features,day_bars,previous_bars):
    # Reuse exactly the eligible full list before concentration cap, once per date.
    result=AS._pick(features,"close_ge5","balanced",day_bars,previous_bars,include_eligible=True)
    return set(result["eligible_symbols"])


def _summary(records):
    n=len(records)
    slots=n*ra.TOP
    costs={}
    for c in ("1","2"):
        cohorts=[r["costs"][c] for r in records]
        m=cr._summary(cohorts)
        observed=[D(s["net_pnl"]) for r in cohorts for s in r["slots"] if s["status"]=="closed"]
        wins=sum(x>0 for x in observed)
        losses=sum(x<0 for x in observed)
        gains=sum((max(D(0),v) for v in observed),D(0))
        loss_amount=sum((max(D(0),-v) for v in observed),D(0))
        m.update(wins=wins,losses=losses,win_rate=wins/len(observed) if observed else None,
                 planned_win_lower=wins/slots if slots else None,
                 planned_win_upper=(wins+m["unresolved_slots"])/slots if slots else None,
                 profit_factor=str(gains/loss_amount) if loss_amount else None,
                 payoff_ratio=str((gains/wins)/(loss_amount/losses)) if wins and losses else None,
                 intentional_cash=sum(r["unfilled"] for r in cohorts),
                 no_fill=sum(s["status"]=="cash" and s["symbol"] is not None for r in cohorts for s in r["slots"]))
        costs[c]=m
    return {"dates":n,"planned":slots,"costs":costs}


def _pass(candidate,baseline,direct):
    if candidate["dates"]<8 or candidate["dates"]!=baseline["dates"] or candidate["dates"]!=direct["dates"]:
        return False
    for c in ("1","2"):
        x,b,d=(v["costs"][c] for v in (candidate,baseline,direct))
        nx,nb,nd=(v["mean_all_cohort_net_return"] for v in (x,b,d))
        if (x["closed_fills"]<8 or x["win_rate"]<.5 or nx is None or nb is None or nd is None
                or nx<=0 or nx<max(nb,nd) or x["planned_win_lower"]<b["planned_win_upper"]):
            return False
    x,b,d=(v["costs"]["2"] for v in (candidate,baseline,direct))
    return (x["mean_all_cohort_net_return"]>max(b["mean_all_cohort_net_return"],d["mean_all_cohort_net_return"])
            or x["planned_win_lower"]>b["planned_win_upper"])


def _choose(summaries):
    candidates=[(key,v) for key,v in summaries.items() if key not in BASELINES
                and _pass(v,summaries["heuristic"],summaries["direct_zero"])]
    if not candidates:
        return None
    return min(candidates,key=lambda kv:(-min(m["mean_all_cohort_net_return"] for m in kv[1]["costs"].values()),
                                         -kv[1]["costs"]["2"]["planned_win_lower"],kv[0]))[0]


def evaluate(config,roster_raw,price_raw):
    if config.get("scope")!="mainboard":
        raise ValueError("execution model supports ordinary mainboard only")
    sessions,roster,data,late=ms._load(config,roster_raw,price_raw)
    daily,coverage,_=ms._market_features(config,sessions,roster,data,late)
    train_days,cal,hold=nr._blocks(sessions)
    next_two={a:(b,c) for a,b,c in zip(sessions,sessions[1:],sessions[2:])}
    previous=dict(zip(sessions[1:],sessions))
    models,training=train(config,train_days,daily,coverage,next_two,roster,data)
    spec={"heuristic":("heuristic",0.),"direct_zero":("direct_zero",0.)}
    if models:
        spec.update({f"{a}:{t}":(a,t) for a in ARMS for t in THRESHOLDS})
    records={stage:{k:[] for k in spec} for stage in ("calibration","holdout")}
    skipped={"calibration":[],"holdout":[]}
    def freeze(day,features,keys):
        safe=_safe_symbols(features,data[day],data[previous[day]]) if models else set()
        return {key:_rank(features,models,*spec[key],safe) for key in keys}
    def capture(stage,day,features,keys):
        if not ra._qualified(config,coverage[day]):
            skipped[stage].append(day)
            return
        frozen=freeze(day,features,keys)
        for key,rank in frozen.items():
            selected=[x["symbol"] for x in rank["selected"]]
            records[stage][key].append({"decision":day,"rank":rank,
                "costs":{str(k):cr._cohort(day,*next_two[day],selected,roster,data,k) for k in (1,2)}})
    ms._market_features(config,sessions,roster,data,late,observer=lambda d,f:capture("calibration",d,f,spec),
                        observe_dates=frozenset(cal))
    summary={"calibration":{k:_summary(v) for k,v in records["calibration"].items()}}
    chosen=_choose(summary["calibration"]) if models else None
    keys=(*BASELINES,chosen) if chosen else BASELINES
    records["holdout"]={k:[] for k in keys}
    latest={}
    def hold_capture(day,features):
        if day==sessions[-1]:
            if ra._qualified(config,coverage[day]):
                latest.update(freeze(day,features,keys))
        else:
            capture("holdout",day,features,keys)
    ms._market_features(config,sessions,roster,data,late,observer=hold_capture,observe_dates=frozenset((*hold,sessions[-1])))
    summary["holdout"]={k:_summary(records["holdout"][k]) for k in keys}
    gate=bool(chosen and _pass(summary["holdout"][chosen],summary["holdout"]["heuristic"],summary["holdout"]["direct_zero"]))
    return {"schema":SCHEMA,"dataset_kind":config["dataset_kind"],"session":sessions[-1],
            "manifest_sha256":digest(encoded(config)),"roster_sha256":digest(roster_raw),"bars_sha256":digest(price_raw),
            "coverage":coverage,"training":training,"blocks":{"train":list(train_days),"calibration":list(cal),"holdout":list(hold)},
            "chosen":chosen,"holdout_gate":gate,"eligible_for_manual_review":gate and config["dataset_kind"]=="declared_full",
            "latest_shadow_rankings":latest,"summary":summary,"records":records,"skipped":skipped,
            "automatic_promotion":False,"live_eligible":False,
            "warning":"Scores are uncalibrated historical opening proxies, not execution probabilities or guaranteed profits."}


def configure_parser(p):
    ms.configure_parser(p)


def run_cli(args):
    config=json.loads(ms._read(args.manifest,65536),object_pairs_hook=ra._unique)
    report=evaluate(config,ms._read(args.roster,160<<20),ms._read(args.bars,160<<20))
    raw=encoded(report)
    if args.verify:
        if raw!=ms._read(args.verify,100<<20):
            raise ValueError("execution model report differs")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as file:
            file.write(raw)
