"""Independent predeclared synthetic panel and chronological multi-source fusion."""
import random
from copy import deepcopy
from datetime import date, timedelta
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

import pytest
from test_market_scan import raw

from evoquant import market_scan as ms
from evoquant import teacher_fusion as tf
from evoquant import winrate_distillation as wd
from evoquant.cli import main
from evoquant.report import encoded
from evoquant.studio2 import Studio2


def independent_panel(n=112, count=48):
    rng = random.Random(20261231)
    day = date(2025, 1, 2)
    sessions = []
    while len(sessions) < n:
        if day.weekday() < 5:
            sessions.append(day.isoformat())
        day += timedelta(days=1)
    cfg = {"schema": ms.SCHEMA, "as_of": sessions[-1] + "T10:00:00Z", "sessions": sessions,
           "scope": "mainboard", "dataset_kind": "synthetic", "source": "synthetic independent regime seed20261231",
           "roster_source": "synthetic roster"}
    roster, bars = [], []
    cent = D(".01")
    prices = [D("12.00")+D(i)/5 for i in range(count)]
    previous = [0.] * count
    for t, d in enumerate(sessions):
        regime = (t//19)%4
        common = rng.gauss((.002,-.001,0.,-.002)[regime], .005)
        sector = [rng.gauss(0,.007) for _ in range(6)]
        for i in range(count):
            op = prices[i]
            sec = i%6
            ret = (.40,-.35,.05,-.15)[regime]*previous[i] + common + sector[sec] + rng.gauss(0,.012)
            ret = max(-.085,min(.085,ret))
            close = max(cent,(op*(1+D(str(ret)))).quantize(cent,rounding=ROUND_HALF_UP))
            upper = max((op*D("1.10")).quantize(cent,rounding=ROUND_HALF_UP), op+cent)
            symbol = str(601001+i)
            volume = 100000+i*1234+rng.randint(0,20000)
            roster.append([d,symbol,f"sector-{sec}","normal",d+"T01:00:00Z"])
            bars.append([d,symbol,op,max(op,close),min(op,close),close,volume,
                         (close*volume).quantize(cent),upper,d+"T07:30:00Z"])
            prices[i]=close
            previous[i]=ret
    return cfg,raw(ms.ROSTER,roster),raw(ms.BARS,bars)


@pytest.fixture(scope="module")
def evaluated():
    cfg,a,b=independent_panel()
    return cfg,a,b,tf.evaluate(cfg,a,b)


def mock_bundle(report):
    required=report["training"]["teacher_training_keys"]
    teachers=[]
    for i in range(2):
        teachers.append({"schema":wd.TEACHER_SCHEMA,"target":wd.TARGET,
                         "source":f"independent test fixture {i}","authorization":"owner-authorized-output",
                         "training_keys_sha256":report["training"]["teacher_training_keys_sha256"],
                         "rows":[{"decision_date":d,"symbol":s,"score_as_of":d+"T10:00:00Z",
                                  "training_label_through":h,"score":(.6 if int(s)%(2+i)==0 else .4)}
                                 for d,s,h,_ in required]})
    return {"schema":tf.BUNDLE,"teachers":teachers}


def test_purged_meta_fold_weights_and_fixed_holdout(evaluated):
    _,_,_,r=evaluated
    t=r["training"]
    assert t["status"]=="trained_frozen" and len(t["folds"])==2
    first,second=t["folds"]
    assert first["prior_brier"] is None and first["meta_records"]==0
    assert second["meta_label_through"] < min(second["score_dates"])
    assert set(second["meta_dates"]) <= set(first["score_dates"])
    assert second["prior_brier"]
    assert sum(second["teacher_weights"].values()) == pytest.approx(1)
    assert all(v>0 for v in second["teacher_weights"].values())
    assert not r["automatic_promotion"] and not r["declared_history_gate"]
    assert all(set(row["ranks"])==set(tf.ARMS) for row in r["records"]["holdout"])


def test_external_bundle_dedupe_and_strict_training_scope(evaluated):
    cfg,a,b,r=evaluated
    bundle=mock_bundle(r)
    external=tf.evaluate(cfg,a,b,encoded(bundle))
    assert len(external["training"]["teachers"])==4
    assert len(external["training"]["external_teachers"])==2
    assert external["external_provenance_unverified"] and not external["declared_history_gate"]
    required=r["training"]["teacher_training_keys"]
    for change in ("name","vector","future"):
        bad=deepcopy(bundle)
        if change=="name":
            bad["teachers"][1]["source"]=bad["teachers"][0]["source"].upper()
        elif change=="vector":
            bad["teachers"][1]["rows"]=bad["teachers"][0]["rows"]
        else:
            bad["teachers"][1]["rows"][0]["decision_date"]=r["feature_date_blocks"][2][0]
        with pytest.raises(ValueError):
            tf._bundle(encoded(bad),required)


def test_holdout_mutation_cannot_change_training_or_decisions(evaluated):
    cfg,a,b,r=evaluated
    import csv
    import io

    rows=list(csv.reader(io.StringIO(b.decode())))[1:]
    changed=raw(ms.BARS,[row for row in rows if row[0]!=cfg["sessions"][-1]])
    other=tf.evaluate(cfg,a,changed)
    assert other["training"]==r["training"]
    assert [row["ranks"] for row in other["records"]["holdout"]]==[row["ranks"] for row in r["records"]["holdout"]]
    assert not other["summaries"]["holdout"]["gate"]


def test_desktop_and_cli_exact_replay(evaluated,tmp_path):
    cfg,a,b,r=evaluated
    m,ro,p,bundle,o=[tmp_path/x for x in ("m.json","r.csv","p.csv","bundle.json","report.json")]
    m.write_bytes(encoded(cfg))
    ro.write_bytes(a)
    p.write_bytes(b)
    bundle.write_bytes(encoded(mock_bundle(r)))
    cmd=["multi-teacher-fusion","--manifest",str(m),"--roster",str(ro),"--bars",str(p),"--teacher-bundle",str(bundle)]
    assert main([*cmd,"--out",str(o)])==0
    bridge=Studio2(tmp_path/"work")
    args={k:bridge._tools._register_selection("multi-teacher-fusion",k,v)["token"] for k,v in
          {"scan_manifest":m,"scan_roster":ro,"scan_bars":p,"teacher_bundle":bundle,"scan_report":o}.items()}
    report=bridge.run_action("multi-teacher-fusion",args)
    assert report["ok"],report
    assert report["result"]["data"]["verified"] and len(report["result"]["rows"])==24
    assert any(row["模型"]=="等权学生" for row in report["result"]["rows"])
