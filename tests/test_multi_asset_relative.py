from datetime import date, timedelta
from decimal import Decimal as D
from itertools import pairwise

import pytest

from evoquant import multi_asset_relative as ma
from evoquant.report import digest, encoded


def fixture(tmp_path):
    assets={}
    for k,s in enumerate(ma.ASSETS):
        rows=[",".join(ma.HEADER)]
        for i in range(1035):
            d=date(2024,1,1)+timedelta(days=i)
            x=D(100+k*70)+D(i)/10+D((i*(k+1))%17)/10
            rows.append(f"{d},{x},{x+1},{x-1},{x+1},100,10000,20")
        raw=("\n".join(rows)+"\n").encode()
        f=tmp_path/f"{s}.csv"
        f.write_bytes(raw)
        assets[s]={"file":f.name,"sha256":digest(raw),"pool":f"synthetic-{s}"}
    spec={"schema":ma.INPUT,"dataset_kind":"synthetic","source_url":"synthetic",
          "license":"not applicable","source_notes":"synthetic mechanism fixture, not sourced data","assets":assets}
    path=tmp_path/"manifest.json"
    path.write_bytes(encoded(spec))
    return path,spec


def test_causal_prefix_and_mapping_order(tmp_path):
    path,_=fixture(tmp_path)
    _,panel,bounds=ma.load_manifest(path)
    i=bounds["calibration"][0]
    assert ma.features(panel,i)==ma.features({k:v[:i+1] for k,v in reversed(list(panel.items()))},i)
    assert all(len(x)==ma.DIM for x in ma.features(panel,i).values())
    assert ma.select(panel,i,"relative_momentum",None,None)==ma.select(
        {k:v[:i+1] for k,v in reversed(list(panel.items()))},i,"relative_momentum",None,None)


def test_exact_costs_and_nonoverlapping_cycles(tmp_path):
    path,_=fixture(tmp_path)
    _,panel,bounds=ma.load_manifest(path)
    report=ma.evaluate(panel,bounds,"calibration","equal_cohort")
    assert report["base"]["closed_cycles"]==72*2
    for cost in report.values():
        for arm in ma.ASSETS:
            rows=[r for r in cost["cycles"] if r["symbol"]==arm]
            assert all(a["exit"]<=b["entry"] for a,b in pairwise(rows))
        pnl=sum(D(r["net_pnl"]) for r in cost["cycles"])
        assert abs(D(cost["net_return"])-pnl/10000)<D("1e-25")
        a=cost["cycles"][0]
        assert a["signal"]=="2025-01-01" and a["entry"]=="2025-01-02" and a["exit"]=="2025-01-07"
    assert D(report["double"]["net_return"])<D(report["base"]["net_return"])


def test_no_trade_not_win(tmp_path):
    path,_=fixture(tmp_path)
    _,panel,bounds=ma.load_manifest(path)
    report=ma.evaluate(panel,bounds,"holdout","cash")
    assert not ma.gate(report)
    assert all(x["win_rate"] is None and x["closed_cycles"]==0 and D(x["net_return"])==0 for x in report.values())


def test_tamper_and_missing_date_and_duplicate(tmp_path):
    path,spec=fixture(tmp_path)
    file=tmp_path/spec["assets"]["AAVE"]["file"]
    raw=file.read_bytes()
    file.write_bytes(raw.replace(b"10000,20",b"10001,20",1))
    with pytest.raises(ValueError,match="hash"):
        ma.load_manifest(path)
    with pytest.raises(ValueError,match="non-contiguous"):
        ma.parse(b"\n".join(raw.splitlines()[:5]+raw.splitlines()[6:])+b"\n")
    file.write_bytes(raw)
    other=tmp_path/spec["assets"]["LINK"]["file"]
    other.write_bytes(raw)
    spec["assets"]["LINK"]["sha256"]=digest(raw)
    path.write_bytes(encoded(spec))
    with pytest.raises(ValueError,match="duplicate economic path"):
        ma.load_manifest(path)


def test_frozen_calibration_and_replay(tmp_path):
    path,spec=fixture(tmp_path)
    _,panel,bounds=ma.load_manifest(path)
    models={k:{"weights":[0.]*(13 if k=="own_direct" else ma.DIM),"intercept":.006} for k in ma.MODELS}
    thresholds,trials=ma.calibrate(panel,bounds,models)
    outputs=ma.frozen_outputs(panel,bounds,models,thresholds)
    report={"schema":ma.REPORT,"manifest":spec,"models":models,"thresholds":thresholds,"trials":trials,"outputs":outputs}
    assert ma.replay(path,report)["training_reverified"] is False
    report["thresholds"]["own_direct"]=999
    with pytest.raises(ValueError,match="replay differs"):
        ma.replay(path,report)


def test_incomplete_declared_panel_audit_not_training(tmp_path):
    path,spec=fixture(tmp_path)
    file=tmp_path/spec["assets"]["AAVE"]["file"]
    raw=file.read_bytes().splitlines()
    data=b"\n".join(raw[:3]+raw[4:])+b"\n"
    file.write_bytes(data)
    spec["assets"]["AAVE"]["sha256"]=digest(data)
    path.write_bytes(encoded(spec))
    audit=ma.audit_manifest(path)
    assert not audit["eligible"] and audit["filled_days"]==0 and not audit["model_scores_computed"]
    assert audit["periods"][0]["missing_dates"]==["2024-01-03"]
    with pytest.raises(ValueError,match="non-contiguous"):
        ma.load_manifest(path)


def test_desktop_actual_entry_and_replay(tmp_path):
    from evoquant.studio2 import Studio2

    path,spec=fixture(tmp_path)
    studio=Studio2(tmp_path/"work")
    key="multi-asset-relative-audit"
    token=studio._tools._register_selection(key,"relative_manifest",path)["token"]
    result=studio.run_action(key,{"relative_manifest":token})
    assert result["ok"] and len(result["result"]["rows"])==6
    _,panel,bounds=ma.load_manifest(path)
    models={k:{"weights":[0.]*(13 if k=="own_direct" else ma.DIM),"intercept":.006} for k in ma.MODELS}
    thresholds,trials=ma.calibrate(panel,bounds,models)
    outputs=ma.frozen_outputs(panel,bounds,models,thresholds)
    report=tmp_path/"report.json"
    report.write_bytes(encoded({"schema":ma.REPORT,"manifest":spec,"models":models,
                                "thresholds":thresholds,"trials":trials,"outputs":outputs}))
    key="multi-asset-relative-replay"
    args={k:studio._tools._register_selection(key,k,p)["token"]
          for k,p in (("relative_manifest",path),("relative_report",report))}
    result=studio.run_action(key,args)
    assert result["ok"] and len(result["result"]["rows"])==28


def test_future_prices_never_enter_prior_features(tmp_path):
    from dataclasses import replace
    path,_=fixture(tmp_path)
    _,panel,_=ma.load_manifest(path)
    i=400
    mutated={k:tuple(replace(r,opening=D(9000),closing=D(8000),quote_volume=D(3))
                     if j>i else r for j,r in enumerate(v)) for k,v in panel.items()}
    assert ma.features(panel,i)==ma.features(mutated,i)
    assert ma.features(panel,i+5)!=ma.features(mutated,i+5)
