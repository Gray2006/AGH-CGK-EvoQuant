"""Concentration-aware, cost-gated A-share selection research, never live execution."""
from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal as D
from pathlib import Path

from . import market_rank_audit as ra
from . import market_scan as ms
from . import net_return_policy as nr
from . import ranked_cohort_replay as cr
from .report import digest, encoded

SCHEMA="evoquant.ashare-selection/1"
POLICIES=("baseline","diversified","balanced","regime")
F=ms.FEATURES.index


def _pick(features,target,policy,day_bars,previous_bars,*,include_eligible=False):
    """Only close-known values. Freeze exact sorted scores and rejection reasons."""
    if policy not in POLICIES or target not in ms.TARGETS:
        raise ValueError("unknown fixed selector")
    ranked=[]
    rejected=Counter()
    explanations={}
    for f in features:
        score=ms._heuristic(f,target)
        heuristic=score
        heat=vol=near=0.
        if policy in ("balanced","regime"):
            b=day_bars[f.symbol]
            band=cr._band(previous_bars.get(f.symbol),b)
            if band is None:
                rejected["ordinary_band_unknown"]+=1
                continue
            if b.high==b.low==b.upper:
                rejected["one_price_ceiling"]+=1
                continue
            # Explicitly today's close proxy, not tomorrow's opening price.
            px=D(str(b.close))
            if cr._entry_quantity(cr._tick(px*D("1.002"),cr.ROUND_CEILING),2)==0:
                rejected["stressed_close_lot_unaffordable"]+=1
                continue
            r=f.ranks
            x=f.raw
            market,sector=x[F("market_breadth")],x[F("sector_breadth")]
            if market<.35 and sector<.5:
                rejected["weak_market_and_peers"]+=1
                continue
            # Risk penalty only on close-known overheating/volatility.
            heat=max(0.,r[F("momentum5")]-.85)*20
            vol=max(0.,r[F("volatility5")]-.8)*15
            near=5. if b.upper is not None and b.close>=.995*b.upper else 0.
            if policy=="regime":
                leader=35*r[F("stock_relative")]+25*r[F("sector_relative")]+20*r[F("volume_ratio")]+20*r[F("close_location")]
                strength=100*(.55*sector+.45*market)
                score=.60*score+.25*leader+.15*strength
            score-=heat+vol+near
            if score < (60. if market<.4 else 52.):
                rejected["score_below_fixed_risk_floor"]+=1
                continue
        ranked.append((f.symbol,f.sector,score))
        explanations[f.symbol]={"base_score":round(heuristic,6),"risk_penalty":round(heat+vol+near,6),
            "market_breadth":round(f.raw[F("market_breadth")],6),"sector_breadth":round(f.raw[F("sector_breadth")],6),
            "sector_relative":round(f.raw[F("sector_relative")],6),"stock_relative":round(f.raw[F("stock_relative")],6),
            "volume_ratio":round(f.raw[F("volume_ratio")],6)}
    ranked.sort(key=lambda x:(-x[2],x[0]))
    selected=[]
    sectors=Counter()
    for s,sec,score in ranked:
        if policy!="baseline" and sectors[sec]>=2:
            continue
        sectors[sec]+=1
        selected.append({"symbol":s,"sector":sec,"score":round(score,10),**explanations[s]})
        if len(selected)==ra.TOP:
            break
    return {"ranking_sha256":digest(encoded(ranked)), "candidate_count":len(ranked),"selected":selected,
            "rejected":dict(sorted(rejected.items())),"sector_counts":dict(sorted(sectors.items())),
            "unfilled":ra.TOP-len(selected),"probability":None,
            **({"eligible_symbols":[r[0] for r in ranked]} if include_eligible else {})}


def _freeze(features,day,previous,data):
    return {t:{p:_pick(features,t,p,data[day],data.get(previous,{})) for p in POLICIES} for t in ms.TARGETS}


def _outcomes(frozen,day,entry,exit_,roster,data):
    result={}
    for target,policies in frozen.items():
        labels={}
        for p,rank in policies.items():
            selected=rank["selected"]
            for row in selected:
                s=row["symbol"]
                if s not in labels:
                    labels[s]=ra._label_for(s,day,entry,roster,data,target)
            events=[{**row,"label":labels[row["symbol"]][0],"label_status":labels[row["symbol"]][1]} for row in selected]
            result.setdefault(target,{})[p]={"rank":rank,"events":events,"bounds":ra._bounds(events),
                "costs":{str(k):cr._cohort(day,entry,exit_,[x["symbol"] for x in selected],roster,data,k) for k in (1,2)}}
    return result


def _summary(records):
    n=len(records)
    selected=sum(r["bounds"]["selected"] for r in records)
    known=sum(r["bounds"]["known"] for r in records)
    hits=sum(r["bounds"]["hits"] for r in records)
    unknown=selected-known
    slots=n*ra.TOP
    costs={}
    for k in ("1","2"):
        cohorts=[r["costs"][k] for r in records]
        m=cr._summary(cohorts)
        observed=[D(s["net_pnl"]) for r in cohorts for s in r["slots"] if s["status"]=="closed"]
        wins=sum(x>0 for x in observed)
        losses=sum(x<0 for x in observed)
        gains=sum((max(D(0),v) for v in observed),D(0))
        loss_amount=sum((max(D(0),-v) for v in observed),D(0))
        m.update(wins=wins,losses=losses,win_rate=wins/len(observed) if observed else None,
                 planned_win_lower=wins/slots if slots else None,
                 profit_factor=str(gains/loss_amount) if loss_amount else None,
                 payoff_ratio=str((gains/wins)/(loss_amount/losses)) if wins and losses else None,
                 intentional_cash=sum(r["unfilled"] for r in cohorts))
        costs[k]=m
    return {"dates":n,"planned":slots,"selected":selected,"known":known,"hits":hits,"unknown":unknown,
            "known_fraction":known/selected if selected else None,"hit_lower":hits/slots if slots else None,
            "hit_upper":(hits+unknown)/slots if slots else None,"costs":costs}


def _pass(candidate,baseline):
    a,b=candidate,baseline
    if (a["dates"]<8 or a["dates"]!=b["dates"] or not a["selected"] or a["known_fraction"]<.95
            or b["known_fraction"] is None or b["known_fraction"]<.95
            or a["hit_lower"]<b["hit_upper"]):
        return False
    for k in ("1","2"):
        x,y=a["costs"][k],b["costs"][k]
        nx,ny=x["mean_all_cohort_net_return"],y["mean_all_cohort_net_return"]
        if (x["closed_fills"]<8 or x["win_rate"]<.5 or nx is None or ny is None or nx<=0 or nx<ny):
            return False
    return (a["hit_lower"]>b["hit_upper"] or
            a["costs"]["2"]["mean_all_cohort_net_return"]>b["costs"]["2"]["mean_all_cohort_net_return"])


def _select(summary):
    base=summary["baseline"]
    passed=[p for p in POLICIES[1:] if _pass(summary[p],base)]
    if not passed:
        return None
    return min(passed,key=lambda p:(-min(x["mean_all_cohort_net_return"] for x in summary[p]["costs"].values()),
                                    -summary[p]["hit_lower"],p))


def evaluate(config,roster_raw,price_raw):
    if config.get("scope")!="mainboard":
        raise ValueError("ordinary A-share mainboard only")
    sessions,roster,data,late=ms._load(config,roster_raw,price_raw)
    _,coverage,_=ms._market_features(config,sessions,roster,data,late)
    train,cal,hold=nr._blocks(sessions)
    previous=dict(zip(sessions[1:],sessions))
    next_two={a:(b,c) for a,b,c in zip(sessions,sessions[1:],sessions[2:])}
    records={stage:{t:{p:[] for p in POLICIES} for t in ms.TARGETS} for stage in ("calibration","holdout")}
    skipped={"calibration":[],"holdout":[]}
    latest={}
    # Freeze all ranks in a calibration pass, decide candidate, then evaluate holdout.
    def capture(stage,day,features):
        if not ra._qualified(config,coverage[day]):
            skipped[stage].append(day)
            return
        frozen=_freeze(features,day,previous[day],data)
        res=_outcomes(frozen,day,*next_two[day],roster,data)
        for t,x in res.items():
            for p,r in x.items():
                records[stage][t][p].append({"decision":day,**r})
    ms._market_features(config,sessions,roster,data,late,observer=lambda d,f:capture("calibration",d,f),observe_dates=frozenset(cal))
    summaries={"calibration":{t:{p:_summary(r) for p,r in v.items()} for t,v in records["calibration"].items()}}
    chosen={t:_select(v) for t,v in summaries["calibration"].items()}
    def hold_capture(day,features):
        if day==sessions[-1]:
            if ra._qualified(config,coverage[day]):
                latest.update(_freeze(features,day,previous[day],data))
        else:
            capture("holdout",day,features)
    ms._market_features(config,sessions,roster,data,late,observer=hold_capture,observe_dates=frozenset((*hold,sessions[-1])))
    summaries["holdout"]={t:{p:_summary(r) for p,r in v.items()} for t,v in records["holdout"].items()}
    gates={t:bool(p and _pass(summaries["holdout"][t][p],summaries["holdout"][t]["baseline"])) for t,p in chosen.items()}
    full=config["dataset_kind"]=="declared_full"
    return {"schema":SCHEMA,"manifest_sha256":digest(encoded(config)),"roster_sha256":digest(roster_raw),
            "bars_sha256":digest(price_raw),"dataset_kind":config["dataset_kind"],"session":sessions[-1],
            "scope":config["scope"],"coverage":coverage,"blocks":{"unused":list(train),"calibration":list(cal),"holdout":list(hold)},
            "skipped":skipped,"chosen":chosen,"research_gates":gates,"eligible_for_manual_review":{t:full and g for t,g in gates.items()},
            "summary":summaries,"latest_shadow_rankings":latest,"records":records,
            "automatic_promotion":False,"live_eligible":False,
            "warning":"Shadow research scores, not calibrated probabilities; no proof of executable orders or actual full-market source."}


def configure_parser(p):
    ms.configure_parser(p)


def run_cli(args):
    config=json.loads(ms._read(args.manifest,65536),object_pairs_hook=ra._unique)
    result=evaluate(config,ms._read(args.roster,160<<20),ms._read(args.bars,160<<20))
    raw=encoded(result)
    if args.verify:
        if raw!=ms._read(args.verify,100<<20):
            raise ValueError("selection report differs")
        print("VERIFIED")
    else:
        with Path(args.out).open("xb") as file:
            file.write(raw)
