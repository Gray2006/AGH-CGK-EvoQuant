"""Flow balance, time causality and strict replay mechanics."""

import csv
import io
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from evoquant import liquidity_flow as lf
from evoquant.data import parse
from evoquant.report import encoded


def input_rows(n=45):
    start=date(2020,1,1)
    records=[]
    generic=["date,open,close,volume,tradable"]
    for i in range(n):
        d=str(start+timedelta(days=i))
        p=D(10)+D(i%7)/10
        records.append([d,str(p),str(p+D(".5")),str(p-D(".5")),str(p),str(100+i),
                        str(1000+i*10),str(10+i),d+"T01:00:00+00:00",d+"T22:00:00+00:00",
                        str(100+i), "1",str(100+i),"2","5",str(5+i),"50","500",str(50+i),str(500+i*10)])
        generic.append(f"{d},{p},{p},{100+i},1")
    return records, ("\n".join(generic)+"\n").encode()


def csv_raw(rows):
    s=io.StringIO(newline="")
    w=csv.writer(s,lineterminator="\n")
    w.writerow(lf.FLOW_HEADER)
    w.writerows(rows)
    return s.getvalue().encode()


def test_daily_flow_counts_and_exact_amounts():
    rows,_=input_rows()
    parsed=lf.parse_flow(csv_raw(rows))
    assert len(parsed)==45
    for column,value in ((14,"6"),(16,"49"),(18,"0"),(8,"2020-02-01T01:00:00+00:00")):
        bad=deepcopy(rows)
        bad[0][column]=value
        with pytest.raises(ValueError):
            lf.parse_flow(csv_raw(bad))
    with pytest.raises(ValueError,match="missing"):
        lf.parse_flow(csv_raw(rows[:3]+rows[4:]))


def test_features_and_decisions_cannot_read_future():
    data,_=input_rows()
    rows=lf.parse_flow(csv_raw(data))
    x=lf.features(rows,30)
    assert len(x)==25 and all(-1<=v<=1 for v in x)
    later=rows[:31]+[replace(r,closing=D(1000),base_volume=D(10**8)) for r in rows[31:]]
    assert lf.features(later,30)==x
    model={"weights":[.03]*25,"intercept":.005}
    a=lf.decisions(rows,22,45,"student",model,0.)
    b=lf.decisions(later,22,45,"student",model,0.)
    assert a[:9]==b[:9]
    assert all(len(set(a[i:i+5]))<=1 for i in range(0,len(a),5))


def test_frozen_execution_rejects_modified_result(monkeypatch,tmp_path):
    data,raw=input_rows(n=100)
    rows=lf.parse_flow(csv_raw(data))
    snapshot=parse(raw)
    bounds={"train":(0,40),"calibration":(40,70),"holdout":(70,100)}
    obj={"test_fixture":"not real data"}
    monkeypatch.setattr(lf,"load_manifest",lambda path:(obj,rows,snapshot,bounds))
    models={k:{"weights":[0.]* (13 if k=="price_direct" else 25),"intercept":.01} for k in lf.MODELS}
    thresholds={k:None for k in lf.MODELS}
    outputs={role:{arm:lf.evaluate_arm(rows,snapshot,bounds,role,arm,models.get(arm),thresholds.get(arm))
                   for arm in (*lf.MODELS,*lf.BASELINES)} for role in ("calibration","holdout")}
    report={"schema":lf.REPORT,"manifest":obj,"input_sha256":snapshot.sha256,
            "models":models,"thresholds":thresholds,"outputs":outputs,
            "automatic_promotion":False,"live_eligible":False}
    result=lf.replay_report(tmp_path/"fixture.json",report)
    assert result["execution_replay_verified"] and not result["model_training_reverified"]
    assert result["outputs"]["holdout"]["student"]["costs"]["base"]["cycles"]["closed_cycle_win_rate"] is None
    tampered=deepcopy(report)
    tampered["outputs"]["holdout"]["student"]["costs"]["base"]["metrics"]["net_return"]="0.9"
    with pytest.raises(ValueError,match="differs"):
        lf.replay_report(tmp_path/"fixture.json",tampered)
    assert encoded(result)


def test_no_trade_count_not_called_a_win():
    _,raw=input_rows()
    snapshot=parse(raw)
    rows=lf.parse_flow(csv_raw(input_rows()[0]))
    result=lf.evaluate_arm(rows,snapshot,{"holdout":(22,45)},"holdout","student",
                           {"weights":[0.]*25,"intercept":1.},None)
    assert result["active_decision_days"]==0
    assert result["costs"]["base"]["cycles"]["closed_cycle_win_rate"] is None
