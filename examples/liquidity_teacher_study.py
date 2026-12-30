"""Actual optional sklearn teacher training; core desktop only needs frozen coefficients for replay."""

from __future__ import annotations

import argparse
from decimal import Decimal as D
from pathlib import Path

from evoquant import liquidity_flow as lf
from evoquant import spot_teacher_replay as st
from evoquant import teacher_fusion as tf
from evoquant.report import digest, encoded
from evoquant.walkforward import stress_config


def samples(rows,snapshot,stop):
    cfg=stress_config(st.BASE)
    buy=(1+D(cfg.slippage_bps)/10000)*(1+D(cfg.fee_bps)/10000)
    sell=(1-D(cfg.slippage_bps)/10000)*(1-D(cfg.fee_bps)/10000)
    output=[]
    for i in range(21,stop-6):
        x=lf.features(rows,i)
        y=snapshot.bars[i+6].open*sell/(snapshot.bars[i+1].open*buy)-1-2*D(cfg.fee_fixed)/D(8000)
        output.append((i,x,max(-.2,min(.2,float(y)))))
    return output


def weights(scores,prior):
    names=list(scores)
    if len(prior)<20:
        return {k:1/len(names) for k in names},[[k] for k in names],None
    errors={k:sum((scores[k][i]-y)**2 for i,_,y in prior)/len(prior) for k in names}
    groups=[[k] for k in names]
    for i,a in enumerate(names):
        for b in names[i+1:]:
            av=[scores[a][j] for j,_,_ in prior]
            bv=[scores[b][j] for j,_,_ in prior]
            if tf._correlation(av,bv)>=.98:
                ga=next(x for x in groups if a in x)
                gb=next(x for x in groups if b in x)
                if ga is not gb:
                    ga.extend(gb)
                    groups.remove(gb)
    strengths=[1/(.0001+sum(errors[k] for k in g)/len(g)) for g in groups]
    result={}
    for g,v in zip(groups,strengths,strict=True):
        mass=.5/len(groups)+.5*v/sum(strengths)
        for k in g:
            result[k]=mass/len(g)
    return result,groups,errors


def fit(rows,snapshot,stop):
    import sklearn
    from sklearn.ensemble import GradientBoostingRegressor, HistGradientBoostingRegressor, RandomForestRegressor
    from sklearn.linear_model import HuberRegressor, Ridge
    from threadpoolctl import threadpool_limits

    items=samples(rows,snapshot,stop)
    if len(items)<120:
        raise ValueError("insufficient fixed training history")
    a,b=len(items)//2,len(items)*3//4
    makers={
        "ridge":lambda:Ridge(alpha=10.),
        "huber":lambda:HuberRegressor(alpha=.1,epsilon=1.35,max_iter=500),
        "hgb":lambda:HistGradientBoostingRegressor(max_iter=40,max_leaf_nodes=7,max_depth=3,l2_regularization=1.,
                                               early_stopping=False,random_state=0),
        "forest":lambda:RandomForestRegressor(n_estimators=64,max_depth=4,min_samples_leaf=15,random_state=0,n_jobs=1),
        "boost":lambda:GradientBoostingRegressor(n_estimators=40,max_depth=2,min_samples_leaf=15,
                                               learning_rate=.05,random_state=0),
    }
    scores={k:{} for k in makers}
    folds=[]
    earlier=[]
    oof=[]
    adaptive=[]
    equal=[]
    with threadpool_limits(limits=1):
        for start,end in ((a,b),(b,len(items))):
            boundary=items[start][0]
            train=[x for x in items[:start] if x[0]+6<boundary]
            test=items[start:end]
            assert train and test and max(i for i,_,_ in train)+6<boundary
            for name,create in makers.items():
                model=create()
                model.fit([x for _,x,_ in train],[y for _,_,y in train])
                for (i,_,_),p in zip(test,model.predict([x for _,x,_ in test]),strict=True):
                    scores[name][i]=max(-.2,min(.2,float(p)))
            meta=[x for x in earlier if x[0]+6<boundary]
            mass,groups,errors=weights(scores,meta)
            for i,x,y in test:
                oof.append((i,x,y))
                adaptive.append(.5*y+.5*sum(mass[k]*v[i] for k,v in scores.items()))
                equal.append(.5*y+.5*sum(v[i] for v in scores.values())/len(scores))
            folds.append({"training_records":len(train),"score_records":len(test),
                          "last_training_label":str(rows[max(i for i,_,_ in train)+6].day),
                          "score_start":str(rows[boundary].day),
                          "meta_records":len(meta),"last_meta_label":str(rows[max(i for i,_,_ in meta)+6].day) if meta else None,
                          "weights":mass,"correlation_groups":groups,"mse":errors})
            earlier.extend(test)
        y=[v for _,_,v in oof]
        x=[v for _,v,_ in oof]
        models={}
        for arm,target,dimension in (("student",adaptive,25),("equal_student",equal,25),
                                     ("full_direct",y,25),("price_direct",y,13)):
            model=Ridge(alpha=10.).fit([v[:dimension] for v in x],target)
            models[arm]={"weights":list(map(float,model.coef_)),"intercept":float(model.intercept_)}
            lf.validate_model(models[arm],arm)
    return models,{"teacher_version":f"scikit-learn {sklearn.__version__}","teachers":list(makers),
                   "training_records":len(items),"oof_records":len(oof),"folds":folds,
                   "teacher_scores_sha256":digest(encoded({k:sorted(v.items()) for k,v in scores.items()})),
                   "adaptive_target_sha256":digest(encoded(adaptive)),"equal_target_sha256":digest(encoded(equal))}


def calibration(rows,snapshot,bounds,models):
    thresholds,candidates={},{}
    for arm,model in models.items():
        tries=[]
        for threshold in lf.THRESHOLDS:
            r=lf.evaluate_arm(rows,snapshot,bounds,"calibration",arm,model,threshold)
            m={k:v["metrics"] for k,v in r["costs"].items()}
            cycles={k:v["cycles"] for k,v in r["costs"].items()}
            eligible=all(
                D(m[key]["net_return"])>0 and D(m[key]["max_drawdown"])<=D(".20")
                and cycles[key]["closed_cycles"]>=3 and cycles[key]["closed_cycle_win_rate"]>=.5
                for key in m
            )
            tries.append({"threshold":threshold,"eligible":eligible,
                          "worst_net_return":str(min(D(v["net_return"]) for v in m.values())),
                          "worst_drawdown":str(max(D(v["max_drawdown"]) for v in m.values())),
                          "metrics":m,"cycles":cycles})
        passed=[r for r in tries if r["eligible"]]
        best=max(passed,key=lambda r:(D(r["worst_net_return"]),-D(r["worst_drawdown"]),r["threshold"])) if passed else None
        thresholds[arm]=best["threshold"] if best else None
        candidates[arm]=tries
    return thresholds,candidates


def evaluate(manifest):
    obj,rows,snapshot,bounds=lf.load_manifest(manifest)
    models,training=fit(rows,snapshot,bounds["train"][1])
    thresholds,threshold_trials=calibration(rows,snapshot,bounds,models)
    outputs={role:{arm:lf.evaluate_arm(rows,snapshot,bounds,role,arm,models.get(arm),thresholds.get(arm))
                   for arm in (*lf.MODELS,*lf.BASELINES)} for role in ("calibration","holdout")}
    return {"schema":lf.REPORT,"manifest":obj,"input_sha256":snapshot.sha256,
            "training":training,"models":models,"thresholds":thresholds,"threshold_trials":threshold_trials,
            "outputs":outputs,"automatic_promotion":False,"live_eligible":False,
            "warning":"2024 training and 2025 known development; 2026 fixed holdout single-pool proxy, not actual execution."}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    result=evaluate(args.manifest)
    with args.out.open("xb") as file:
        file.write(encoded(result))


if __name__=="__main__":
    main()
