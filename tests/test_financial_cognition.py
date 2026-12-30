import copy
import json
import sqlite3
from pathlib import Path

import pytest

from evoquant.financial_cognition import (
    ADVISORY,
    FEEDBACK,
    Memory,
    evaluate,
    read,
    research_packet,
    run_research_advisor,
    validate_advisory,
)
from evoquant.report import encoded

FIXTURE = Path(__file__).parents[1] / "examples/financial_cognition_synthetic.json"


def sample():
    return read(FIXTURE)


def outcome(receipt):
    return {"schema":FEEDBACK,"receipt_id":receipt,"event_at":"2025-01-06T08:00:00Z",
            "available_at":"2025-01-06T08:01:00Z","net_edge_bps":20,"benchmark_edge_bps":5,
            "evidence_sha256":"a"*64}


def test_fast_path_is_local_causal_and_untrained():
    data=sample()
    r=evaluate(data)
    assert r["disposition"]=="research_consensus" and r["route"]=="fast_local"
    assert r["research_score"]==0.5 and r["declared_double_cost_edge_bps"]==20
    assert not r["score_is_calibrated_probability"] and not r["execution_enabled"]
    assert r["model_calls"]==0 and r["excluded_evidence_count"]==1
    assert r["declared_world_paths"][1]["nodes"]==["DEMO-A","DEMO-SECTOR","DEMO-COMMODITY"]
    changed=copy.deepcopy(data)
    changed["evidence"][-1]["object"]="DIFFERENT-FUTURE"
    later=evaluate(changed)
    for k in ("as_of_evidence","experts","disposition","research_score","declared_world_paths"):
        assert r[k]==later[k]
    assert later["receipt_id"]!=r["receipt_id"]


def test_revisions_conflicts_and_unavailable_expert_are_explicit():
    data=sample()
    d=copy.deepcopy(data["evidence"][0])
    d.update(id="revision", object="corrected trend", available_at="2025-01-03T07:20:00Z")
    data["evidence"].append(d.copy())
    r=evaluate(data)
    assert r["disposition"]=="abstain" and "unverified_specialist_evidence" in r["reasons"]
    assert "p1" not in {f["id"] for f in r["as_of_evidence"]}
    d.update(id="other-source",source="other",source_sha256="e"*64, object="contradiction")
    data["evidence"].append(d.copy())
    r=evaluate(data)
    assert "evidence_conflict" in r["reasons"] and r["conflicts"]==["demo-price"]


def test_duplicate_experts_horizons_cost_risk_and_disagreement():
    data=sample()
    first=copy.deepcopy(data["experts"][0])
    first.update(id="z-clone",family="event")
    data["experts"].append(first)
    other=copy.deepcopy(data["experts"][1])
    other.update(id="z-long",horizon_minutes=7200,score=-0.9)
    data["experts"].append(other)
    r=evaluate(data)
    assert len(r["experts"])==2 and r["different_horizons_not_merged"][0]["score"]==-0.9
    assert r["ignored_experts"][0]["reason"]=="duplicate_evidence_footprint"
    data["experts"][1]["score"]=-0.4
    data["risk"].update(data_health="stale", estimated_cost_bps=20,risk_budget_ok=False)
    r=evaluate(data)
    assert r["route"]=="slow_research_requested" and r["disposition"]=="abstain"
    assert set(r["reasons"]) >= {"expert_direction_conflict","data_stale","risk_budget_rejected","does_not_clear_double_cost"}


def test_model_advisor_only_authorized_slow_route_and_scoped():
    data=sample()
    calls=[]
    def adapter(packet,budget):
        calls.append((packet,budget))
        return {"input_tokens":20,"output_tokens":10,"response":{"schema":ADVISORY,
            "receipt_id":packet["receipt_id"],"proposals":[{"action":"request_backtest",
            "evidence_ids":["p1"],"question":"Compare fixed cash baseline."}]}}
    report=evaluate(data)
    assert run_research_advisor(report,adapter,approved=True,token_budget=100)["model_calls"]==0
    data["risk"]["data_health"]="missing"
    report=evaluate(data)
    assert run_research_advisor(report,adapter)["model_calls"]==0
    result=run_research_advisor(report,adapter,approved=True,token_budget=100)
    assert result["reported_tokens"]==30 and len(calls)==1 and not result["advisory"]["verified_claims"]
    assert "future" not in {r["id"] for r in research_packet(report)["evidence_refs"]}
    malicious=copy.deepcopy(result["advisory"])
    malicious={k:malicious[k] for k in ("schema","receipt_id","proposals")}
    malicious["proposals"][0]["action"]="execute_order"
    with pytest.raises(ValueError):
        validate_advisory(report,malicious)
    malicious["proposals"][0].update(action="request_data",evidence_ids=["future"])
    with pytest.raises(ValueError):
        validate_advisory(report,malicious)


def test_delayed_feedback_idempotence_and_scope_exclusion(tmp_path):
    memory=Memory.create(tmp_path/"memory.sqlite")
    data=sample()
    receipt=memory.remember(data)
    assert memory.remember(data)==receipt
    changed=copy.deepcopy(data)
    changed["request"]["phase"]="holdout"
    with pytest.raises(ValueError,match="same observation scope"):
        memory.remember(changed)
    changed=copy.deepcopy(data)
    changed["evidence"][-1]["object"]="new future ignored"
    with pytest.raises(ValueError,match="same observation scope"):
        memory.remember(changed)
    o=outcome(receipt)
    with pytest.raises(ValueError,match="not mature"):
        memory.feedback(o,as_of="2025-01-06T08:00:00Z")
    done=memory.feedback(o,as_of="2025-01-06T09:00:00Z")
    assert done["training_candidate"]
    assert memory.feedback(o,as_of="2025-01-06T09:05:00Z")==done
    assert memory.audit(as_of="2025-01-06T08:00:00Z")["cgk_training_candidates"]==[]
    after=memory.audit(as_of="2025-01-06T09:00:00Z")
    assert after["cgk_training_candidates"]==[{"sample_id":receipt,"label":"benchmark_outperformed","passed":True}]
    assert after["requires_host_replay_before_learning"] and after["cgk_writes"]==0
    with pytest.raises(ValueError,match="conflicting feedback"):
        memory.feedback({**o,"net_edge_bps":30},as_of="2025-01-06T09:00:00Z")
    changed=copy.deepcopy(data)
    changed["request"].update(instrument="DEMO-HOLDOUT",phase="holdout")
    other=memory.remember(changed)
    memory.feedback(outcome(other),as_of="2025-01-06T09:00:00Z")
    assert len(memory.audit(as_of="2025-01-06T09:00:00Z")["cgk_training_candidates"])==1
    with sqlite3.connect(memory.path) as db:
        db.execute("UPDATE outcomes SET payload=? WHERE id=?",(b"{}",receipt))
    with pytest.raises(ValueError,match="integrity"):
        memory.audit(as_of="2025-01-06T09:00:00Z")


def test_input_invalid_and_receipt_detects_tampering(tmp_path):
    data=sample()
    for change in (
        lambda d:d["request"].update(as_of="2025-01-03"),
        lambda d:d["risk"].update(estimated_cost_bps=float("nan")),
        lambda d:d["experts"][0].update(evidence_ids=["p1","p1"]),
        lambda d:d["experts"][0].update(score=2),
        lambda d:d["evidence"][0].update(available_at="2020-01-01T00:00:00Z"),
    ):
        d=copy.deepcopy(data)
        change(d)
        with pytest.raises(ValueError):
            evaluate(d)
    r=evaluate(data)
    r["research_score"]=0.99
    with pytest.raises(ValueError,match="integrity"):
        research_packet(r)
    p=tmp_path/"duplicate.json"
    p.write_text('{"a":1,"a":2}')
    with pytest.raises(ValueError,match="duplicate"):
        read(p)


def test_desktop_and_cli_actual_entry_points(tmp_path):
    from evoquant.cli import main
    from evoquant.studio2 import Studio2

    output=tmp_path/"core.json"
    cmd=["financial-cognition","--input",str(FIXTURE)]
    assert main([*cmd,"--out",str(output)])==0 and main([*cmd,"--verify",str(output)])==0
    assert json.loads(output.read_text())["research_score"]==0.5
    db=tmp_path/"memory.sqlite"
    assert main(["financial-memory-record","--input",str(FIXTURE),"--db",str(db),"--create"])==0
    feedback=tmp_path/"feedback.json"
    feedback.write_bytes(encoded(outcome(json.loads(output.read_text())["receipt_id"])))
    assert main(["financial-memory-feedback","--input",str(feedback),"--db",str(db),"--as-of","2025-01-07T00:00:00Z"])==0
    assert main(["financial-memory-audit","--db",str(db),"--as-of","2025-01-07T00:00:00Z"])==0
    ui=Studio2(tmp_path/"work")
    token=ui._tools._register_selection("financial-cognition","cognition_input",FIXTURE)["token"]
    result=ui.run_action("financial-cognition",{"cognition_input":token})
    assert result["ok"] and result["tool"]=="cgk"
    assert result["result"]["rows"][0]["研究分数"]==0.5
    stress=tmp_path/"stress.json"
    assert main(["financial-cognition-stress","--input",str(FIXTURE),"--out",str(stress)])==0
    assert main(["financial-cognition-stress","--input",str(FIXTURE),"--verify",str(stress)])==0
    token=ui._tools._register_selection("financial-cognition-stress","cognition_input",FIXTURE)["token"]
    result=ui.run_action("financial-cognition-stress",{"cognition_input":token})
    assert result["ok"] and len(result["result"]["rows"])==4



def test_fixed_sensitivity_not_a_causal_backtest():
    from evoquant.financial_cognition import stress_scenarios

    data=sample()
    data["risk"]["estimated_cost_bps"]="10"
    r=stress_scenarios(data)
    assert r["base_disposition"]=="research_consensus"
    assert all(x["disposition"]=="abstain" for x in r["cases"])
    assert not r["causal_effect_verified"] and r["backtests"]==0 and r["model_calls"]==0


def test_slow_packet_puts_conflict_and_cited_evidence_before_unrelated_rows():
    data=sample()
    for i in range(25):
        row=copy.deepcopy(data["evidence"][0])
        row.update(id=f"000-unrelated-{i}",key=f"other-{i}",subject=f"UNRELATED-{i}")
        data["evidence"].append(row)
    data["risk"]["data_health"]="missing"
    def adapter(packet,budget):
        ids={r["id"] for r in packet["evidence_refs"]}
        assert {"p1","s1","s2"} <= ids and len(ids)==16
        return {"response":{"schema":ADVISORY,"receipt_id":packet["receipt_id"],"proposals":[]},
                "input_tokens":100,"output_tokens":5}
    assert run_research_advisor(evaluate(data),adapter,approved=True,token_budget=200)["model_calls"]==1
