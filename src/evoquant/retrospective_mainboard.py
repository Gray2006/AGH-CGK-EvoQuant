"""Non-PIT, fixed descriptive retrospective price replay; never market certification."""
from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal as D
from itertools import pairwise
from pathlib import Path
from statistics import median

from . import market_rank_audit as ra
from . import market_scan as ms
from . import ranked_cohort_replay as cr
from .report import digest, encoded

INPUT="evoquant.retrospective-mainboard-input/1"
AUDIT="evoquant.retrospective-mainboard-audit/1"
REPORT="evoquant.retrospective-mainboard-replay/1"
HEADER=("session","symbol","open","high","low","close","prev_close","volume","amount","upper_price","lower_price")
ARMS=("trend5","trend20","sample_relative_volume","cash")


@dataclass(frozen=True)
class Bar:
    opening:D
    high:D
    low:D
    close:D
    prev:D
    volume:D
    amount:D|None
    upper:D|None
    lower:D|None


def _number(x,optional=False):
    if optional and x=="":
        return None
    if not isinstance(x,str) or len(x)>35 or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,8})?",x):
        raise ValueError("invalid bounded source decimal")
    value=D(x)
    if value<=0 or value>D("1e15"):
        raise ValueError("source observations must be positive")
    return value


def load(path):
    path=Path(path)
    spec=json.loads(ms._read(path,65536),object_pairs_hook=ra._unique)
    ms._fields(spec,("schema","dataset_kind","source","revision","declared_license","calendar_source","calendar",
                    "symbols","bars_file","bars_sha256","limitations"))
    if spec["schema"]!=INPUT or spec["dataset_kind"] not in ("synthetic","retrospective_public_sample"):
        raise ValueError("explicit non-PIT retrospective input required")
    for k in ("source","revision","declared_license","calendar_source"):
        if not isinstance(spec[k],str) or not spec[k].strip() or len(spec[k])>500:
            raise ValueError("explicit source metadata required")
    if (not isinstance(spec["limitations"],list) or not spec["limitations"] or
            any(not isinstance(x,str) or not x.strip() or len(x)>500 for x in spec["limitations"])):
        raise ValueError("state known source limitations")
    days,symbols=spec["calendar"],spec["symbols"]
    if (not isinstance(days,list) or not 22<=len(days)<=366 or days!=sorted({ms._day(d) for d in days})
            or not isinstance(symbols,list) or not 2<=len(symbols)<=32 or symbols!=sorted({ms._symbol(s) for s in symbols})
            or any(not ms._scope(s,"mainboard") for s in symbols)):
        raise ValueError("bounded fixed ordinary-board calendar and declared symbols required")
    name=spec["bars_file"]
    if not isinstance(name,str) or Path(name).name!=name or not name.endswith(".csv"):
        raise ValueError("same-directory named CSV only")
    p=path.parent/name
    if p.is_symlink() or p.resolve().parent!=path.parent.resolve():
        raise ValueError("invalid local retrospective path")
    raw=ms._read(p,8<<20)
    if digest(raw)!=spec["bars_sha256"]:
        raise ValueError("source hash differs")
    bars={d:{} for d in days}
    reader=csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
    if tuple(next(reader,[]))!=HEADER:
        raise ValueError("unexpected retrospective panel header")
    for row in reader:
        if len(row)!=len(HEADER):
            raise ValueError("invalid row width")
        day,s=row[:2]
        if day not in bars or s not in symbols or s in bars[day]:
            raise ValueError("duplicate or undeclared observation")
        op,hi,lo,cl,prev,vol=(_number(v) for v in row[2:8])
        amount,upper,lower=(_number(v,True) for v in row[8:])
        if not lo<=min(op,cl)<=max(op,cl)<=hi or vol!=vol.to_integral_value():
            raise ValueError("inconsistent OHLC or integer share volume")
        bars[day][s]=Bar(op,hi,lo,cl,prev,vol,amount,upper,lower)
    return spec,bars


def band(b,previous):
    if b is None or previous is None or b.prev!=previous.close or b.upper is None or b.lower is None:
        return False
    upper=max(cr._tick(b.prev*D("1.10")),b.prev+cr.CENT)
    lower=min(cr._tick(b.prev*D("0.90")),b.prev-cr.CENT)
    return (lower>0 and b.upper==upper and b.lower==lower
            and all(cr._tick(x)==x for x in (b.opening,b.high,b.low,b.close,b.prev))
            and lower<=b.low<=min(b.opening,b.close)<=max(b.opening,b.close)<=b.high<=upper)


def audit(spec,bars):
    missing=[]
    mismatch=[]
    days=spec["calendar"]
    for i,day in enumerate(days):
        for s in spec["symbols"]:
            row=bars[day].get(s)
            if row is None:
                missing.append([day,s])
            elif i and not band(row,bars[days[i-1]].get(s)):
                mismatch.append([day,s])
    return {"schema":AUDIT,"source":spec["source"],"manifest_sha256":digest(encoded(spec)),"symbols":spec["symbols"],
            "expected_rows":len(days)*len(spec["symbols"]),"observed_rows":sum(len(x) for x in bars.values()),
            "missing_rows":missing,"unverified_band_or_continuity":mismatch,
            "complete_calendar_observations":not missing,"source_authorization_independently_verified":False,
            "historical_availability_certified":False,"historical_roster_certified":False,
            "full_market_certified":False,"filled_rows":0,"model_scores_computed":False,"live_eligible":False}


def _scores(spec,bars,i):
    dates=spec["calendar"]
    ret={}
    for s in spec["symbols"]:
        history=[bars[d].get(s) for d in dates[i-20:i+1]]
        if any(b is None for b in history) or not all(band(b,a) for a,b in pairwise(history)):
            continue
        five=float(history[-1].close/history[-6].close-1)
        twenty=float(history[-1].close/history[0].close-1)
        vol=float(history[-1].volume/median(b.volume for b in history[:-1]))
        ret[s]=(five,twenty,vol)
    med=median(x[0] for x in ret.values()) if len(ret)>=2 else None
    scores={"trend5":{},"trend20":{},"sample_relative_volume":{},"cash":{}}
    for s,(five,twenty,vol) in ret.items():
        scores["trend5"][s]=five
        scores["trend20"][s]=twenty
        if med is not None:
            scores["sample_relative_volume"][s]=twenty+.25*(five-med)+.01*math.tanh(math.log(vol))
    return {k:(min((s for s,p in v.items() if p>0),key=lambda s:(-v[s],s),default=None),digest(encoded(v)))
            for k,v in scores.items()}


def _slot(s,day,entry,exit_,bars,mult):
    out={"symbol":s,"status":"unresolved","reason":None,"quantity":0,"net_pnl":None}
    def cash(reason):
        return {**out,"status":"cash","reason":reason,"net_pnl":"0.00"}
    if s is None:
        return cash("intentional_cash")
    a,b,c=(bars[d].get(s) for d in (day,entry,exit_))
    if not band(b,a):
        return {**out,"reason":"entry_band_or_continuity_unknown"}
    px=cr._tick(b.opening*(1+D(".001")*mult),cr.ROUND_CEILING)
    if b.opening>=b.upper or px>b.upper:
        return cash("entry_upper_limit_proxy_block")
    qty=cr._entry_quantity(px,mult)
    if not qty:
        return cash("entry_lot_unaffordable")
    fee=cr._commission(px*qty,mult)
    out.update(quantity=qty,buy_price=cr._money(px),buy_fee=cr._money(fee))
    if not band(c,b):
        return {**out,"reason":"exit_band_or_continuity_unknown"}
    sell=cr._tick(c.opening*(1-D(".001")*mult),cr.ROUND_FLOOR)
    if c.opening<=c.lower or sell<c.lower:
        return {**out,"reason":"exit_lower_limit_proxy_block"}
    sell_fee=cr._sell_fee(sell*qty,mult)
    net=(sell-px)*qty-fee-sell_fee
    return {**out,"status":"closed","reason":"opening_proxy_closed","sell_price":cr._money(sell),
            "sell_fee":cr._money(sell_fee),"net_pnl":cr._money(net)}


def summarize(rows):
    n=len(rows)
    known=[D(x["net_pnl"]) for x in rows if x["net_pnl"] is not None]
    closed=[D(x["net_pnl"]) for x in rows if x["status"]=="closed"]
    wins=sum(x>0 for x in closed)
    unknown=n-len(known)
    return {"planned":n,"closed":len(closed),"wins":wins,"unresolved":unknown,
            "cash":sum(x["status"]=="cash" for x in rows),
            "closed_win_rate":wins/len(closed) if closed else None,
            "planned_win_lower":wins/n if n else None,"planned_win_upper":(wins+unknown)/n if n else None,
            "mean_complete_net_fraction":float(sum(known,D(0))/len(known)/cr.CAPITAL) if known else None,
            "mean_all_net_fraction":float(sum(known,D(0))/n/cr.CAPITAL) if n and not unknown else None}


def replay(spec,bars):
    report=audit(spec,bars)
    if not report["complete_calendar_observations"]:
        raise ValueError("incomplete declared sample; audit only, no retrospective strategy replay")
    days=spec["calendar"]
    decisions=[(i,_scores(spec,bars,i)) for i in range(20,len(days)-2,2)]
    results={k:{} for k in ARMS}
    for k in ARMS:
        for mult in (1,2):
            rows=[]
            for i,ranking in decisions:
                s,sha=ranking[k]
                row=_slot(s,days[i],days[i+1],days[i+2],bars,mult)
                rows.append({"signal":days[i],"entry":days[i+1],"exit":days[i+2],"rank_sha256":sha,**row})
            results[k][str(mult)]={"summary":summarize(rows),"records":rows}
    return {"schema":REPORT,"audit":report,"outputs":results,"dataset_kind":spec["dataset_kind"],
            "automatic_promotion":False,"live_eligible":False,
            "warning":"Retrospective fixed rules on a small non-PIT sample only. No actual orders, live fills, model promotion or market-wide claims."}


def configure_parser(p):
    p.add_argument("--manifest",type=Path,required=True)
    p.add_argument("--replay",action="store_true")
    out=p.add_mutually_exclusive_group(required=True)
    out.add_argument("--out",type=Path)
    out.add_argument("--verify",type=Path)


def run_cli(args):
    spec,bars=load(args.manifest)
    result=replay(spec,bars) if args.replay else audit(spec,bars)
    raw=encoded(result)
    if args.verify:
        if raw!=ms._read(args.verify,64<<20):
            raise ValueError("retrospective report differs")
        print("VERIFIED")
    else:
        with args.out.open("xb") as file:
            file.write(raw)
