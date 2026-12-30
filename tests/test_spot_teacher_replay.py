"""Replay does not require sklearn, and never claims independent training verification."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from evoquant import spot_teacher_replay as st
from evoquant.report import digest, encoded
from evoquant.studio2 import Studio2


def fixture(calibrated=False):
    day = date(2020,1,1)
    closes = [D(10) + D((i//10)%3) / 2 + D(i%10)/50 for i in range(160)]
    raw = ("date,open,close,volume,tradable\n" + "\n".join(
        f"{day+timedelta(days=i)},{p},{p},100000,1" for i,p in enumerate(closes)
    )+"\n").encode()
    m={"schema":"evoquant.spot-teacher-input/1","dataset_kind":"synthetic","instrument":"SYNTH",
       "quote_currency":"TEST","source_url":"synthetic","license":"synthetic",
       "csv_sha256":digest(raw),"source_notes":"test only"}
    snap=st.validate_input(raw,m,calibrated=calibrated)
    weights={k:[0.]*14 for k in ("student","equal","hard","teacher_linear")}
    weights["teacher_nonlinear"]=[0.]*19
    training={"threshold_calibration":{"threshold":1.}} if calibrated else {}
    report={"schema":"evoquant.spot-teacher-backtest/"+("2" if calibrated else "1"),
            "manifest":m,"training":training,"model_weights":weights,
            "training_end":str(snap.bars[int(len(snap.bars)*.6)-1].day),
            "outputs":st.replay_frozen(snap,weights,training,calibrated=calibrated),
            "automatic_promotion":False,"live_eligible":False}
    return raw,report


@pytest.mark.parametrize("calibrated",[False,True])
def test_exact_execution_and_no_false_training_claim(calibrated):
    raw,r=fixture(calibrated)
    result=st.verify_execution(raw,r)
    assert result["execution_replay_verified"] and not result["teacher_training_reverified"]
    assert result["outputs"]["holdout"]["costs"]["double"]["student"]["cycles"]["closed_cycle_win_rate"] is None
    tampered=deepcopy(r)
    tampered["outputs"]["holdout"]["costs"]["double"]["student"]["metrics"]["net_return"]="0.9"
    with pytest.raises(ValueError,match="differs"):
        st.verify_execution(raw,tampered)
    with pytest.raises(ValueError,match="binding"):
        st.verify_execution(raw+b"\n",r)


def test_desktop_execution_replay_and_metadata(tmp_path):
    raw,r=fixture(True)
    p,q=tmp_path/"prices.csv",tmp_path/"report.json"
    p.write_bytes(raw)
    q.write_bytes(encoded(r))
    bridge=Studio2(tmp_path/"work")
    args={k:bridge._tools._register_selection("spot-teacher-replay",k,v)["token"]
          for k,v in {"spot_csv":p,"spot_report":q}.items()}
    output=bridge.run_action("spot-teacher-replay",args)
    assert output["ok"],output
    assert output["result"]["data"]["verified"] is False
    assert output["result"]["data"]["report"]["execution_replay_verified"]
    assert len(output["result"]["rows"])==36
    assert all(x["执行复验"]=="已通过（未重新训练）" for x in output["result"]["rows"])


def test_bad_frozen_weights_and_threshold_refuse():
    raw,r=fixture(True)
    r["model_weights"]["student"]=[float("nan")]*14
    with pytest.raises(ValueError,match="weights"):
        st.verify_execution(raw,r)
    raw,r=fixture(True)
    r["training"]["threshold_calibration"]["threshold"]=True
    with pytest.raises(ValueError,match="threshold"):
        st.verify_execution(raw,r)
