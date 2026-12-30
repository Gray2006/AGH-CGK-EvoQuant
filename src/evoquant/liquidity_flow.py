"""Strict local directional-flow panel and dependency-free frozen model research replay."""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, localcontext
from decimal import Decimal as D
from pathlib import Path
from statistics import median

from . import spot_teacher_replay as st
from .data import parse
from .engine import run
from .market_rank_audit import _unique
from .report import digest, encoded
from .research import subset
from .walkforward import stress_config

FLOW_HEADER = (
    "date", "open_usdc_per_uni", "high_usdc_per_uni", "low_usdc_per_uni", "close_usdc_per_uni",
    "volume_uni", "volume_usdc", "swap_count", "first_swap_utc", "last_swap_utc",
    "first_block", "first_log_index", "last_block", "last_log_index",
    "buy_uni_swap_count", "sell_uni_swap_count", "buy_uni_volume_uni", "buy_uni_volume_usdc",
    "sell_uni_volume_uni", "sell_uni_volume_usdc",
)
PERIODS = (
    ("train", "2024-01-01", "2024-12-31"),
    ("calibration", "2025-01-01", "2025-12-31"),
    ("holdout", "2026-01-01", "2026-10-31"),
)
INPUT = "evoquant.liquidity-flow-input/1"
REPORT = "evoquant.liquidity-teacher/1"
REPLAY = "evoquant.liquidity-teacher-execution-replay/1"
THRESHOLDS = (0., .0025, .005, .01, .02)
MODELS = ("student", "equal_student", "full_direct", "price_direct")
BASELINES = ("trend20", "hold", "cash")


@dataclass(frozen=True)
class Flow:
    day: date
    opening: D
    high: D
    low: D
    closing: D
    base_volume: D
    quote_volume: D
    count: int
    buy_count: int
    sell_count: int
    buy_base: D
    buy_quote: D
    sell_base: D
    sell_quote: D


def _decimal(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 80 or not value.isascii() or not value.replace(".", "", 1).isdigit():
        raise ValueError("invalid bounded unsigned decimal")
    x = D(value)
    if not x.is_finite() or x < 0 or x > D("1e18"):
        raise ValueError("invalid observation")
    return x


def _count(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 16:
        raise ValueError("invalid count")
    return int(value)


def parse_flow(raw):
    if len(raw) > 32 << 20:
        raise ValueError("flow CSV too large")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ()) != FLOW_HEADER:
        raise ValueError("directional flow CSV header mismatch")
    rows = []
    with localcontext() as ctx:
        ctx.prec = 100
        for line, r in enumerate(reader, 2):
            if None in r or any(v is None or v == "" for v in r.values()) or line > 5002:
                raise ValueError("bounded complete flow rows required")
            d = date.fromisoformat(r["date"])
            if d.isoformat() != r["date"] or (rows and d - rows[-1].day != timedelta(days=1)):
                raise ValueError("missing, reordered or duplicate flow dates")
            o,h,l,c = (_decimal(r[k]) for k in FLOW_HEADER[1:5])
            bv,qv = (_decimal(r[k]) for k in FLOW_HEADER[5:7])
            count = _count(r["swap_count"])
            buy,sell = (_count(r[k]) for k in ("buy_uni_swap_count","sell_uni_swap_count"))
            bb,bq,sb,sq = (_decimal(r[k]) for k in (
                "buy_uni_volume_uni","buy_uni_volume_usdc","sell_uni_volume_uni","sell_uni_volume_usdc"))
            first,last = (datetime.fromisoformat(r[k]) for k in ("first_swap_utc","last_swap_utc"))
            if (not 0 < l <= min(o,c) <= max(o,c) <= h or bv <= 0 or qv <= 0 or count <= 0
                    or buy+sell != count or bb+sb != bv or bq+sq != qv
                    or first.utcoffset()!=timedelta(0) or last.utcoffset()!=timedelta(0)
                    or first.date()!=d or last.date()!=d or first>last
                    or (_count(r["first_block"]),_count(r["first_log_index"])) >
                       (_count(r["last_block"]),_count(r["last_log_index"]))):
                raise ValueError(f"inconsistent price/flow/count/order: {d}")
            if ((buy==0)!=(bb==0 and bq==0) or (sell==0)!=(sb==0 and sq==0)
                    or (buy>0 and (bb<=0 or bq<=0)) or (sell>0 and (sb<=0 or sq<=0))):
                raise ValueError("direction counts and amount mismatch")
            rows.append(Flow(d,o,h,l,c,bv,qv,count,buy,sell,bb,bq,sb,sq))
    if not rows:
        raise ValueError("empty flow table")
    return rows


def _local_file(folder, name, sha):
    if not isinstance(name,str) or Path(name).name != name or not name.endswith(".csv"):
        raise ValueError("manifest must refer to a local CSV basename")
    p=folder/name
    if p.is_symlink() or not p.is_file() or p.resolve().parent!=folder or p.stat().st_size>32<<20:
        raise ValueError("invalid bounded workbook file")
    raw=p.read_bytes()
    if digest(raw)!=sha:
        raise ValueError("frozen local CSV hash mismatch")
    return raw


def load_manifest(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
        raise ValueError("bounded local manifest required")
    obj=json.loads(path.read_bytes(),object_pairs_hook=_unique)
    if not isinstance(obj,dict) or set(obj)!={"schema","source_url","license","instrument","periods","source_notes"}:
        raise ValueError("explicit liquidity data manifest required")
    if (obj["schema"]!=INPUT or obj["source_url"]!="https://doi.org/10.5281/zenodo.24342126"
            or obj["license"]!="CC BY 4.0" or obj["instrument"]!="UNI/USDC Uniswap v3 0.3%"
            or not isinstance(obj["source_notes"],str) or not obj["source_notes"].strip()
            or not isinstance(obj["periods"],list) or len(obj["periods"])!=3):
        raise ValueError("manifest does not match fixed research source")
    rows=[]
    generic=[b"date,open,close,volume,tradable"]
    bounds={}
    for item,(role,start,end) in zip(obj["periods"],PERIODS,strict=True):
        if not isinstance(item,dict) or set(item)!={"role","flow_file","flow_sha256","generic_file","generic_sha256"} or item["role"]!=role:
            raise ValueError("unexpected fixed period manifest")
        folder=path.parent.resolve()
        f=parse_flow(_local_file(folder,item["flow_file"],item["flow_sha256"]))
        raw=_local_file(folder,item["generic_file"],item["generic_sha256"])
        snap=parse(raw)
        if str(f[0].day)!=start or str(f[-1].day)!=end or len(f)!=len(snap.bars):
            raise ValueError("period differs from preregistered dates")
        with localcontext() as ctx:
            ctx.prec=100
            for x,b in zip(f,snap.bars,strict=True):
                if (b.day!=x.day or b.open!=x.opening.quantize(D("0.00000001"),rounding=ROUND_HALF_EVEN)
                    or b.close!=x.closing.quantize(D("0.00000001"),rounding=ROUND_HALF_EVEN)
                    or b.volume!=int(x.base_volume.to_integral_value(rounding=ROUND_FLOOR)) or not b.tradable):
                    raise ValueError("flow does not reconcile to executable input")
        bounds[role]=(len(rows),len(rows)+len(f))
        rows.extend(f)
        generic.extend(raw.splitlines()[1:])
    combined=parse(b"\n".join(generic)+b"\n")
    return obj,rows,combined,bounds


def _relative(value, prior):
    m=median(prior)
    return math.tanh(math.log(max(float(value),1e-20)/max(float(m),1e-20)))


def _imbalance(a,b):
    return float((a-b)/(a+b)) if a+b else 0.


def features(rows, index):
    if index<21:
        return None
    h=rows[index-21:index+1]
    h20=h[1:-1]
    now=h[-1]
    price=st.features([x.closing for x in h]).ranks
    price=tuple(2*x-1 for x in price)
    def impact(i):
        x,y=h[i-1],h[i]
        return abs(math.log(float(y.closing/x.closing)))/float(y.quote_volume)
    hist_impact=[impact(i) for i in range(1,len(h)-1)]
    liquidity=(
        _relative(now.base_volume,[x.base_volume for x in h20]),
        _relative(now.quote_volume,[x.quote_volume for x in h20]),
        _relative(now.count,[x.count for x in h20]),
        _relative(now.quote_volume/now.count,[x.quote_volume/x.count for x in h20]),
        math.tanh(float(now.high/now.low-1)/.10),
        float(2*(now.closing-now.low)/(now.high-now.low)-1) if now.high!=now.low else 0.,
        math.tanh(float(now.closing/now.opening-1)/.10),
        _imbalance(now.buy_base,now.sell_base),
        _imbalance(now.buy_quote,now.sell_quote),
        _imbalance(now.buy_count,now.sell_count),
        sum(_imbalance(x.buy_base,x.sell_base) for x in h[-5:])/5,
        _relative(impact(len(h)-1),hist_impact),
    )
    return price+liquidity


def model_score(model, vector):
    w=model["weights"]
    if vector is None:
        return None
    if len(w) not in (13,25) or len(vector)!=25:
        raise ValueError("unsupported fixed feature dimensions")
    return model["intercept"]+sum(a*b for a,b in zip(w,vector[:len(w)],strict=True))


@dataclass(frozen=True)
class Schedule:
    kind: str
    decisions: tuple[bool,...]

    def validate(self):
        if self.kind not in (*MODELS,*BASELINES) or not self.decisions or any(type(x) is not bool for x in self.decisions):
            raise ValueError("invalid frozen causal decision schedule")

    def invested(self, history):
        return self.decisions[len(history)-1]


def decisions(rows,start,stop,arm,model=None,threshold=None):
    state=False
    out=[]
    for i in range(start,stop):
        if arm=="hold":
            state=True
        elif arm=="cash":
            state=False
        elif arm=="trend20":
            if i>=19:
                state=rows[i].closing>sum((x.closing for x in rows[i-19:i+1]),D(0))/20
        elif (i-start)%5==0:
            score=model_score(model,features(rows,i))
            state=bool(threshold is not None and score is not None and score>threshold)
        out.append(state)
    return tuple(out)


def evaluate_arm(rows,snapshot,bounds,role,arm,model=None,threshold=None):
    start,stop=bounds[role]
    segment=subset(snapshot,start,stop)
    sched=decisions(rows,start,stop,arm,model,threshold)
    result={}
    for cost,cfg in (("base",st.BASE),("double",stress_config(st.BASE))):
        replay=run(segment,cfg,Schedule(arm,sched))
        result[cost]={"metrics":replay["metrics"],"cycles":st.completed_trades(replay),
                      "result_sha256":digest(encoded(replay)),"result":replay}
    return {"decision_sha256":digest(encoded(sched)),"active_decision_days":sum(sched),
            "start":str(segment.bars[0].day),"end":str(segment.bars[-1].day),"costs":result}


def validate_model(model,arm):
    n=13 if arm=="price_direct" else 25
    if (not isinstance(model,dict) or set(model)!={"weights","intercept"}
            or not isinstance(model["weights"],list) or len(model["weights"])!=n
            or any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>10
                   for x in [*model["weights"],model["intercept"]])):
        raise ValueError("invalid frozen model")


def replay_report(manifest_path, report):
    obj,rows,snapshot,bounds=load_manifest(manifest_path)
    if (not isinstance(report,dict) or report.get("schema")!=REPORT or report.get("manifest")!=obj
            or report.get("input_sha256")!=snapshot.sha256 or report.get("live_eligible") is not False
            or report.get("automatic_promotion") is not False):
        raise ValueError("report/manifest or research scope mismatch")
    models=report["models"]
    thresholds=report["thresholds"]
    if set(models)!=set(MODELS) or set(thresholds)!=set(MODELS):
        raise ValueError("unexpected model set")
    for arm in MODELS:
        validate_model(models[arm],arm)
        x=thresholds[arm]
        if x is not None and (type(x) not in (int,float) or x not in THRESHOLDS):
            raise ValueError("invalid preregistered threshold")
    outputs={role:{arm:evaluate_arm(rows,snapshot,bounds,role,arm,models.get(arm),thresholds.get(arm))
                   for arm in (*MODELS,*BASELINES)} for role in ("calibration","holdout")}
    if encoded(outputs)!=encoded(report["outputs"]):
        raise ValueError("frozen liquidity execution differs on replay")
    return {"schema":REPLAY,"execution_replay_verified":True,"model_training_reverified":False,
            "threshold_selection_reverified":False,"live_eligible":False,"report_sha256":digest(encoded(report)),
            "manifest":obj,"thresholds":thresholds,
            "outputs":{role:{arm:{"active_decision_days":x["active_decision_days"],"start":x["start"],"end":x["end"],
                                  "costs":{cost:{"metrics":y["metrics"],"cycles":y["cycles"]} for cost,y in x["costs"].items()}}
                              for arm,x in group.items()} for role,group in outputs.items()},
            "warning":"Local frozen execution replay only; no retraining, threshold selection, live depth or guaranteed execution verification."}


def audit_manifest(manifest_path):
    obj, rows, snapshot, bounds = load_manifest(manifest_path)
    periods = []
    with localcontext() as ctx:
        ctx.prec = 100
        for role,(start,stop) in bounds.items():
            block=rows[start:stop]
            buy=sum(x.buy_count for x in block)
            sell=sum(x.sell_count for x in block)
            total=sum(x.count for x in block)
            periods.append({
                "role":role,"start":str(block[0].day),"end":str(block[-1].day),"days":len(block),
                "swaps":total,"buy_uni_swaps":buy,"sell_uni_swaps":sell,
                "base_volume":str(sum((x.base_volume for x in block),D(0))),
                "quote_volume":str(sum((x.quote_volume for x in block),D(0))),
                "quantity_imbalance":float(
                    (sum((x.buy_base for x in block),D(0))-sum((x.sell_base for x in block),D(0)))
                    /sum((x.base_volume for x in block),D(0))
                ),
                "daily_totals_reconciled":True,
            })
    return {"schema":"evoquant.liquidity-flow-audit/1","manifest":obj,"input_sha256":snapshot.sha256,
            "periods":periods,"local_binding_verified":True,"live_market_certified":False,
            "warning":"Local declared single-pool OHLC/flow sums verified; does not certify external source, liquidity depth, price impact or tradability."}


def configure_audit(parser):
    parser.add_argument("--manifest",type=Path,required=True)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out",type=Path)
    group.add_argument("--verify",type=Path)


def configure_replay(parser):
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)


def _read_report(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>64<<20:
        raise ValueError("bounded local report required")
    return json.loads(path.read_bytes(),object_pairs_hook=_unique)


def run_cli(args):
    if args.action=="liquidity-flow-audit":
        raw=encoded(audit_manifest(args.manifest))
        if args.verify:
            if encoded(_read_report(args.verify))!=raw:
                raise ValueError("flow audit does not match frozen inputs")
            print("VERIFIED")
            return
    else:
        raw=encoded(replay_report(args.manifest,_read_report(args.report)))
    with args.out.open("xb") as file:
        file.write(raw)
    print("VALIDATED")
