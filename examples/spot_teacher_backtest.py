"""Offline independent single-asset teacher research using actual EVO execution engine.

Optional scikit-learn research dependency; not installed by desktop. No network or broker.
"""
from __future__ import annotations

import argparse
import json
from decimal import Decimal as D
from pathlib import Path

from evoquant import teacher_fusion as tf
from evoquant import winrate_distillation as wd
from evoquant.report import digest, encoded
from evoquant.spot_teacher_replay import BASE, SCHEMA, features, replay_frozen, validate_input
from evoquant.walkforward import stress_config


def training_samples(snapshot, stop):
    bars=snapshot.bars
    closes=[b.close for b in bars]
    samples=[]
    stress=stress_config(BASE)
    buy=(1+D(stress.slippage_bps)/10000)*(1+D(stress.fee_bps)/10000)
    sell=(1-D(stress.slippage_bps)/10000)*(1-D(stress.fee_bps)/10000)
    for i in range(20,stop-2):
        f=features(closes[:i+1])
        net=bars[i+2].open*sell/(bars[i+1].open*buy)-1-2*D(stress.fee_fixed)/D(8000)
        samples.append((i,wd.Sample(str(bars[i].day),f,float(net))))
    return samples


def _calibrate_threshold(samples):
    # This input is second-OOF predictions of a student fit on matured first OOF only.
    cuts=len(samples)//2
    halves=(samples[:cuts],samples[cuts:])
    records=[]
    for threshold in (.25,.30,.35,.40,.45,.50,.55):
        selected=[[net for p,net in half if p>threshold] for half in halves]
        means=[sum(x)/len(x) if x else None for x in selected]
        eligible=all(len(x)>=5 for x in selected) and all(x is not None and x>0 for x in means)
        records.append({"threshold":threshold,"selected":list(map(len,selected)),"mean_net":means,
                        "eligible":eligible,"worst_mean":min(means) if eligible else None})
    eligible=[r for r in records if r["eligible"]]
    chosen=max(eligible,key=lambda r:(r["worst_mean"],r["threshold"]))["threshold"] if eligible else 1.
    return {"threshold":chosen,"rows":records,"cash_only":not bool(eligible)}


def fit(snapshot, stop, *, calibrated=False):
    import sklearn
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
    from sklearn.naive_bayes import GaussianNB
    from threadpoolctl import threadpool_limits

    items=training_samples(snapshot,stop)
    if len(items)<65:
        raise ValueError("insufficient training sessions")
    n=len(items)
    cuts=(n//2, n*3//4)
    teachers={"linear":{}, "interaction":{}, "hgb":{}, "forest":{}, "bayes":{}}
    adaptive, equal, records, oof={}, {}, [], []
    prior_record=[]
    threshold=None
    makers={
        "hgb":lambda:HistGradientBoostingClassifier(max_iter=40,max_leaf_nodes=7,max_depth=3,l2_regularization=1.,
                                                  early_stopping=False,random_state=0),
        "forest":lambda:RandomForestClassifier(n_estimators=64,max_depth=4,min_samples_leaf=15,random_state=0,n_jobs=1),
        "bayes":lambda:GaussianNB(var_smoothing=1e-8),
    }
    with threadpool_limits(limits=1):
        for start,end in ((cuts[0],cuts[1]),(cuts[1],n)):
            split=items[start][0]
            train=[s for i,s in items[:start] if i+2<split]
            valid=items[start:end]
            if min(sum(s.y for s in train),sum(1-s.y for s in train))<8:
                raise ValueError("insufficient two-class training fold")
            linear, nonlinear=wd._logistic(train),wd._logistic(train,nonlinear=True)
            for _,s in valid:
                teachers["linear"][s.key]=wd._predict(linear,s.feat)
                teachers["interaction"][s.key]=wd._predict(nonlinear,s.feat,True)
            for name,create in makers.items():
                model=create()
                model.fit([s.feat.ranks for s in train],[s.y for s in train])
                scores=model.predict_proba([s.feat.ranks for _,s in valid])[:,list(model.classes_).index(1)]
                for (_,s),p in zip(valid,scores,strict=True):
                    teachers[name][s.key]=float(p)
            prior=[s for i,s in prior_record if i+2<split]
            weights,groups,errors=tf._weights(teachers,prior)
            if calibrated and prior:
                # The provisional student is fitted only on earlier matured OOF labels.
                provisional=wd._logistic(prior,soft={s.key:adaptive[s.key] for s in prior})
                threshold=_calibrate_threshold([(wd._predict(provisional,s.feat),s.net) for _,s in valid])
            for _,s in valid:
                adaptive[s.key]=.5*s.y+.5*sum(weights[k]*v[s.key] for k,v in teachers.items())
                equal[s.key]=.5*s.y+.5*sum(v[s.key] for v in teachers.values())/len(teachers)
                oof.append(s)
            records.append({"model_label_through":str(snapshot.bars[max(i for i,s in items[:start] if i+2<split)+2].day),
                            "score_from":str(snapshot.bars[split].day),
                            "meta_label_through":str(snapshot.bars[max(i for i,s in prior_record if i+2<split)+2].day)
                            if prior else None,"meta_records":len(prior),"weights":weights,"groups":groups,"brier":errors,
                            "training_records":len(train),"score_records":len(valid)})
            prior_record.extend(valid)
    samples=[s for _,s in items]
    return {"student":wd._logistic(oof,soft=adaptive),"equal":wd._logistic(oof,soft=equal),
            "hard":wd._logistic(oof),"teacher_linear":wd._logistic(samples),
            "teacher_nonlinear":wd._logistic(samples,nonlinear=True)}, {
        "training_records":len(samples),"positive":sum(s.y for s in samples),"oof_records":len(oof),
        "teacher_version":f"scikit-learn {sklearn.__version__}", "folds":records,
        "teacher_prediction_sha256":digest(encoded({k:sorted(v.items()) for k,v in teachers.items()})),
        **({"threshold_calibration":threshold} if calibrated else {}),
    }


def evaluate(raw,manifest,*,calibrated=False):
    snapshot=validate_input(raw,manifest,calibrated=calibrated)
    a=int(len(snapshot.bars)*.6)
    models,training=fit(snapshot,a,calibrated=calibrated)
    outputs=replay_frozen(snapshot,models,training,calibrated=calibrated)
    return {"schema":("evoquant.spot-teacher-backtest/2" if calibrated else SCHEMA),"manifest":manifest,"training":training,"model_weights":models,
            "training_end":str(snapshot.bars[a-1].day),"outputs":outputs,
            "automatic_promotion":False,"live_eligible":False,
            "warning":"Historical single-pool proxy; no exact gas, impact, actual orders, market generalization or guarantee."}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("csv","manifest","out"):
        parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--calibrated",action="store_true")
    args=parser.parse_args()
    report=evaluate(args.csv.read_bytes(),json.loads(args.manifest.read_bytes()),calibrated=args.calibrated)
    with args.out.open("xb") as file:
        file.write(encoded(report))


if __name__=="__main__":
    main()
