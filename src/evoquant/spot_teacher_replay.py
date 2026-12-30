"""Dependency-free replay of frozen spot models; training remains a separate research environment."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal as D
from statistics import pstdev

from . import market_scan as ms
from . import winrate_distillation as wd
from .data import parse
from .engine import Config, run
from .report import digest, encoded
from .research import subset
from .walkforward import stress_config

SCHEMA = "evoquant.spot-teacher-backtest/1"
BASE = Config(initial_cash="10000", fee_fixed="1.00", fee_bps="30", slippage_bps="10",
              max_allocation="0.80", max_drawdown="0.15", max_volume_fraction="0.01")


def features(history):
    if len(history) < 21:
        return None
    h = [float(x) for x in history[-21:]]
    ret = [h[-1]/h[-1-n]-1 for n in (1, 3, 5, 10, 20)]
    sma = [h[-1]/(sum(h[-n:])/n)-1 for n in (5,10,20)]
    changes = [b/a-1 for a,b in itertools.pairwise(h)]
    vol = [pstdev(changes[-n:]) for n in (5,10,20)]
    dd = h[-1]/max(h[-20:])-1
    vol_ratio = vol[0]/max(vol[2],.000001)-1
    values = (*ret,*sma,*vol,dd,vol_ratio)
    scales = (.02,.04,.06,.10,.15,.03,.06,.10,.03,.03,.03,.10,1.)
    ranks = tuple(.5+.5*math.tanh(x/s) for x,s in zip(values,scales,strict=True))
    return ms.Feature("spot","single_asset",tuple(values),ranks)


@dataclass(frozen=True)
class Signal:
    kind: str
    warmup: tuple[str,...]
    weights: tuple[float,...] = ()
    nonlinear: tuple[float,...] = ()

    def validate(self):
        if self.kind not in ("student","equal","hard","teachers","trend5","trend20","hold","cash"):
            raise ValueError("unknown frozen signal")

    def invested(self, history):
        all_history=[D(x) for x in self.warmup]+history
        if self.kind=="hold":
            return bool(history)
        if self.kind=="cash":
            return False
        if self.kind.startswith("trend"):
            k=int(self.kind[5:])
            return len(all_history)>=k and all_history[-1]>sum(all_history[-k:])/k
        f=features(all_history)
        if f is None:
            return False
        p=wd._predict(self.weights,f)
        if self.kind=="teachers":
            p=(p+wd._predict(self.nonlinear,f,True))/2
        return p>.5


@dataclass(frozen=True)
class CalibratedSignal:
    warmup: tuple[str,...]
    weights: tuple[float,...]
    threshold: float

    def validate(self):
        if not 0 <= self.threshold <= 1:
            raise ValueError("invalid frozen threshold")

    def invested(self, history):
        f=features([D(x) for x in self.warmup]+history)
        return bool(f is not None and wd._predict(self.weights,f)>self.threshold)


def completed_trades(result):
    pnl=D(0)
    count=wins=0
    results=[]
    for f in result["fills"]:
        gross,fee=D(f["gross"]),D(f["fee"])
        pnl += gross-fee if f["side"]=="sell" else -gross-fee
        if f["shares_after"]==0:
            count+=1
            wins+=pnl>0
            results.append(str(pnl))
            pnl=D(0)
    return {"closed_cycles":count,"wins":wins,"closed_cycle_win_rate":wins/count if count else None,
            "open_cycle":result["metrics"]["end_shares"]!=0,"closed_cycle_net_pnl":results}


def validate_input(raw,manifest,*,calibrated=False):
    keys={"schema","dataset_kind","instrument","quote_currency","source_url","license","csv_sha256","source_notes"}
    if set(manifest)!=keys or manifest["schema"]!="evoquant.spot-teacher-input/1" or manifest["csv_sha256"]!=digest(raw):
        raise ValueError("explicit source manifest and exact CSV binding required")
    if manifest["dataset_kind"] not in ("synthetic","declared_real"):
        raise ValueError("dataset kind required")
    if any(not isinstance(manifest[k], str) or not manifest[k].strip() for k in keys):
        raise ValueError("manifest requires explicit non-empty text provenance")
    snapshot=parse(raw)
    if not 150<=len(snapshot.bars)<=5000 or any(not b.tradable for b in snapshot.bars):
        raise ValueError("150..5000 complete observed daily sessions required")
    if any(b.day-a.day!=timedelta(days=1) for a,b in zip(snapshot.bars,snapshot.bars[1:])):
        raise ValueError("no date gaps or fabricated daily rows")
    if manifest["dataset_kind"]=="declared_real" and (
        manifest["instrument"]!="UNI/USDC Uniswap v3 0.3%" or manifest["quote_currency"]!="USDC"
        or manifest["license"]!="CC BY 4.0"
        or manifest["source_url"]!="https://doi.org/10.5281/zenodo.24342126"
        or str(snapshot.bars[0].day)!=("2025-01-01" if calibrated else "2024-01-01")
        or str(snapshot.bars[-1].day)!=("2025-12-31" if calibrated else "2024-12-31")
    ):
        raise ValueError("real input differs from preregistered pool/window")
    return snapshot


def replay_frozen(snapshot, models, training, *, calibrated=False):
    lengths={"student":14,"equal":14,"hard":14,"teacher_linear":14,"teacher_nonlinear":19}
    if not isinstance(models,dict) or set(models)!=set(lengths):
        raise ValueError("unexpected frozen model set")
    for key,n in lengths.items():
        w=models[key]
        if not isinstance(w,list) or len(w)!=n or any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>100 for x in w):
            raise ValueError("invalid bounded frozen model weights")
    if calibrated:
        threshold=training.get("threshold_calibration")
        if (not isinstance(threshold,dict) or type(threshold.get("threshold")) not in (int,float)
                or threshold.get("threshold") not in (.25,.30,.35,.40,.45,.50,.55,1.)):
            raise ValueError("unsupported frozen threshold")
    a,b=int(len(snapshot.bars)*.6),int(len(snapshot.bars)*.8)
    outputs={}
    for stage,start,stop in (("calibration",a,b),("holdout",b,len(snapshot.bars))):
        warmup=tuple(str(x.close) for x in snapshot.bars[max(0,start-21):start])
        segment=subset(snapshot,start,stop)
        arms={k:Signal(k,warmup,tuple(models[k])) for k in ("student","equal","hard")}
        arms["teachers"]=Signal("teachers",warmup,tuple(models["teacher_linear"]),tuple(models["teacher_nonlinear"]))
        if calibrated:
            threshold=training["threshold_calibration"]
            arms["calibrated_student"]=CalibratedSignal(warmup,tuple(models["student"]),
                                                        threshold["threshold"] if threshold else 1.)
        for kind in ("trend5","trend20","hold","cash"):
            arms[kind]=Signal(kind,warmup)
        stages={}
        for cost,cfg in (("base",BASE),("double",stress_config(BASE))):
            stages[cost]={}
            for kind,signal in arms.items():
                result=run(segment,cfg,signal)
                stages[cost][kind]={"metrics":result["metrics"],"cycles":completed_trades(result),
                                    "result_sha256":digest(encoded(result)),"result":result}
        outputs[stage]={"start":str(segment.bars[0].day),"end":str(segment.bars[-1].day),"costs":stages}
    return outputs


def verify_execution(raw, report):
    if not isinstance(report,dict) or report.get("schema") not in (SCHEMA,"evoquant.spot-teacher-backtest/2"):
        raise ValueError("unsupported spot teacher report")
    calibrated=report["schema"]!="evoquant.spot-teacher-backtest/1"
    if report.get("automatic_promotion") is not False or report.get("live_eligible") is not False:
        raise ValueError("unsupported research eligibility claims")
    snapshot=validate_input(raw,report["manifest"],calibrated=calibrated)
    cut=int(len(snapshot.bars)*.6)
    if report.get("training_end")!=str(snapshot.bars[cut-1].day):
        raise ValueError("frozen training boundary mismatch")
    outputs=replay_frozen(snapshot,report["model_weights"],report["training"],calibrated=calibrated)
    if encoded(outputs)!=encoded(report["outputs"]):
        raise ValueError("frozen execution report differs on replay")
    return {
        "schema":"evoquant.spot-teacher-execution-replay/1",
        "execution_replay_verified":True,"teacher_training_reverified":False,"live_eligible":False,
        "manifest":report["manifest"],"report_sha256":digest(encoded(report)),
        "training_end":report["training_end"],
        "outputs":{stage:{"start":v["start"],"end":v["end"],
                          "costs":{cost:{arm:{"metrics":x["metrics"],"cycles":x["cycles"]}
                                         for arm,x in group.items()} for cost,group in v["costs"].items()}}
                   for stage,v in outputs.items()},
        "warning":"Replayed declared frozen weights and local execution; not independent re-training, source certification, or actual orders.",
    }
