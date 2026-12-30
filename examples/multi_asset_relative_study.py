"""Optional sklearn pooled model fit with strict chronological date-group folds."""
from __future__ import annotations

import argparse
import warnings
from pathlib import Path

from evoquant import multi_asset_relative as ma
from evoquant.report import digest, encoded


def fit(panel,stop):
    import sklearn
    from liquidity_teacher_study import weights
    from sklearn.compose import TransformedTargetRegressor
    from sklearn.ensemble import GradientBoostingRegressor, HistGradientBoostingRegressor, RandomForestRegressor
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.linear_model import HuberRegressor, Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from threadpoolctl import threadpool_limits

    items=[]
    for i in range(21,stop-6):
        for s,x in ma.features(panel,i).items():
            items.append((i,s,x,ma.label(panel,s,i)))
    dates=sorted({x[0] for x in items})
    a,b=len(dates)//2,len(dates)*3//4
    makers={
        "ridge":lambda:Ridge(alpha=10.),
        "huber":lambda:TransformedTargetRegressor(
            regressor=make_pipeline(StandardScaler(),HuberRegressor(alpha=.1,max_iter=2000)),
            transformer=StandardScaler()),
        "hgb":lambda:HistGradientBoostingRegressor(max_iter=40,max_leaf_nodes=7,max_depth=3,l2_regularization=1.,
                                               early_stopping=False,random_state=0),
        "forest":lambda:RandomForestRegressor(n_estimators=64,max_depth=4,min_samples_leaf=15,random_state=0,n_jobs=1),
        "boost":lambda:GradientBoostingRegressor(n_estimators=40,max_depth=2,min_samples_leaf=15,
                                               learning_rate=.05,random_state=0),
    }
    scores={k:{} for k in makers}
    earlier=[]
    oof=[]
    adaptive=[]
    equal=[]
    folds=[]
    with threadpool_limits(limits=1):
        for first,end in ((a,b),(b,len(dates))):
            start,last=dates[first],dates[end-1]
            train=[r for r in items if r[0]+6<start]
            test=[r for r in items if start<=r[0]<=last]
            for name,maker in makers.items():
                with warnings.catch_warnings():
                    warnings.simplefilter("error",ConvergenceWarning)
                    model=maker().fit([r[2] for r in train],[r[3] for r in train])
                for r,p in zip(test,model.predict([r[2] for r in test]),strict=True):
                    scores[name][(r[0],r[1])]=max(-.2,min(.2,float(p)))
            prior=[((i,s),x,y) for i,s,x,y in earlier if i+6<start]
            mass,groups,errors=weights(scores,prior)
            for i,s,x,y in test:
                oof.append((i,s,x,y))
                adaptive.append(.5*y+.5*sum(mass[k]*v[(i,s)] for k,v in scores.items()))
                equal.append(.5*y+.5*sum(v[(i,s)] for v in scores.values())/len(scores))
            folds.append({"first_signal_index":start,"last_training_label_index":max(r[0] for r in train)+6,
                          "train_records":len(train),"score_records":len(test),"meta_records":len(prior),
                          "weights":mass,"groups":groups,"mse":errors})
            earlier.extend(test)
        y=[r[3] for r in oof]
        x=[r[2] for r in oof]
        models={}
        for arm,target,n in (("own_direct",y,13),("full_direct",y,ma.DIM),
                             ("equal_student",equal,ma.DIM),("adaptive_student",adaptive,ma.DIM)):
            m=Ridge(alpha=10.).fit([r[:n] for r in x],target)
            models[arm]={"weights":list(map(float,m.coef_)),"intercept":float(m.intercept_)}
            ma.validate(models[arm],arm)
    return models,{"teachers":list(makers),"teacher_version":sklearn.__version__,
                   "train_records":len(items),"oof_records":len(oof),"folds":folds,
                   "teacher_scores_sha256":digest(encoded({k:sorted(v.items()) for k,v in scores.items()}))}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    spec,panel,bounds=ma.load_manifest(args.manifest)
    models,training=fit(panel,bounds["train"][1])
    thresholds,trials=ma.calibrate(panel,bounds,models)
    outputs=ma.frozen_outputs(panel,bounds,models,thresholds)
    result={"schema":ma.REPORT,"manifest":spec,"training":training,"models":models,
            "thresholds":thresholds,"trials":trials,"outputs":outputs,
            "automatic_promotion":False,"live_eligible":False}
    with args.out.open("xb") as f:
        f.write(encoded(result))


if __name__=="__main__":
    main()
