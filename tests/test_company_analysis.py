import copy
import json
from pathlib import Path

import pytest

from evoquant.company_analysis import analyze_company, analyze_company_file

FIXTURE = Path(__file__).parents[1] / "examples/company_analysis_synthetic.json"


def sample():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_point_in_time_values_and_future_revision_excluded():
    data = sample()
    result = analyze_company_file(FIXTURE)
    assert result["annual"]["values"]["revenue"] == 120
    assert result["market"]["close_price"] == 6
    m = result["metrics"]
    assert m["revenue_growth"]["value"] == pytest.approx(0.2)
    assert m["net_margin"]["value"] == pytest.approx(0.1)
    assert m["roe_end_equity"]["value"] == pytest.approx(0.15)
    assert m["interest_coverage"]["value"] == 5
    assert m["net_debt"]["value"] == 20
    assert m["free_cash_flow"]["value"] == 12
    assert m["pe"]["value"] == 10
    assert m["fcf_yield"]["value"] == 0.1
    assert not result["source_verified"] and not result["investment_recommendation"]
    data["annual"].pop()
    data["market"].pop()
    from evoquant.report import digest

    assert result.pop("input_sha256") == digest(FIXTURE.read_bytes())
    assert analyze_company(data) == result


def test_missing_negative_base_stale_and_nonconsecutive():
    data = sample()
    data["as_of"] = "2026-09-01T00:00:00Z"
    data["annual"][0]["net_income"] = -10
    data["annual"].pop()
    data["annual"][1]["net_income"] = -2
    data["annual"][1].pop("cash")
    m = analyze_company(data)["metrics"]
    assert m["pe"]["status"] == "not_applicable" and m["pe"]["value"] is None
    assert m["net_income_growth"]["status"] == "not_applicable"
    assert m["net_debt"]["status"] == "missing"
    assert m["revenue_growth"]["status"] == "stale"
    data["annual"].pop(0)
    assert analyze_company(data)["metrics"]["revenue_growth"]["status"] == "missing"


def test_release_cutoff_and_validations(tmp_path):
    data = sample()
    data["as_of"] = "2025-04-20T07:59:59Z"
    out = analyze_company(data)
    assert out["annual"]["period_end"] == "2023-12-31"
    assert out["market"] is None
    assert out["metrics"]["pe"]["status"] == "missing"
    for change in (
        lambda d: d["annual"][1].update(available_at="2024-12-30T00:00:00Z"),
        lambda d: d["annual"][1].update(currency="USD"),
        lambda d: d["annual"][1].update(revenue=True),
        lambda d: d["annual"].append(copy.deepcopy(d["annual"][1])),
        lambda d: d["company"].update(available_at="2099-01-01T00:00:00Z"),
        lambda d: d.update(as_of="2025-04-20"),
    ):
        d = sample()
        change(d)
        with pytest.raises(ValueError):
            analyze_company(d)
    f = tmp_path / "input.json"
    f.write_text('{"schema":"one","schema":"two"}')
    with pytest.raises(ValueError, match="duplicate"):
        analyze_company_file(f)
    f.write_text('{"x":NaN}')
    with pytest.raises(ValueError, match="invalid JSON"):
        analyze_company_file(f)
    f.write_bytes(b" " * ((1 << 20) + 1))
    with pytest.raises(ValueError, match="1 MiB"):
        analyze_company_file(f)


def test_html_escapes_all_source_text_and_labels_synthetic():
    from evoquant.company_analysis import render_company_analysis

    data = sample()
    data["company"]["name"] = '<script>alert("x")</script>'
    html = render_company_analysis(analyze_company(data))
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "公司分析评估" in html and "人工构造，非实际公司" in html
    assert "20.00%" in html and "10.00×" in html
    assert "同比基期" in html and "数据陈旧" not in html


def test_company_desktop_cli_and_flags(tmp_path):
    from evoquant.cli import main
    from evoquant.report import encoded
    from evoquant.studio2 import Studio2

    data=sample()
    data["company"]["industry"]="人工行业"
    data["company"]["business_summary"]="人工业务"
    data["annual"][1]["net_income"]=-2
    source=tmp_path/"company.json"
    source.write_bytes(encoded(data))
    result=tmp_path/"company-result.json"
    args=["company-analysis","--input",str(source)]
    assert main([*args,"--out",str(result)])==0
    assert main([*args,"--verify",str(result)])==0
    report=analyze_company_file(source)
    assert any(x["label"]=="年度净利润" and x["status"]=="attention" for x in report["financial_flags"])
    ui=Studio2(tmp_path/"work")
    token=ui._tools._register_selection("company-analysis","company_input",source)["token"]
    out=ui.run_action("company-analysis",{"company_input":token})
    assert out["ok"],out
    assert out["tool"]=="company" and len(out["result"]["rows"])==21


def test_side_by_side_research_does_not_change_fundamental_or_rank(tmp_path):
    from evoquant.company_analysis import research_context
    from evoquant.report import encoded

    data=sample()
    data["company"]["symbol"]="600000.SH"
    report=analyze_company(data)
    selection=tmp_path/"selection.json"
    selection.write_bytes(encoded({"schema":"evoquant.ashare-selection/1","session":"2024-01-02","dataset_kind":"synthetic",
        "latest_shadow_rankings":{"close_ge5":{"baseline":{"selected":[{"symbol":"600000","score":50.}]}}}}))
    allocation=tmp_path/"allocation.json"
    allocation.write_bytes(encoded({"schema":"evoquant.strategy-sleeve-allocation/1","training_cutoff":"2024-01-02",
        "assets":[{"symbol":"600000","active_slots":1,"cash_vote":"0.5","maximum_asset_target_if_all_votes_on":"0.1"}]}))
    c=research_context(report,selection,allocation)
    assert c["selection"]["matches"][0]["rank"]==1 and c["allocation"]["matches"][0]["active_slots"]==1
    assert not c["source_reports_reverified"] and not c["scores_merged"] and not c["automatic_deployment"]
    assert report==analyze_company(data)


def test_company_cache_context_never_revalues_history_or_fabricates_quote(tmp_path):
    from dataclasses import asdict, replace

    from evoquant.company_analysis import company_quote_context
    from evoquant.live_data import BATCH_SCHEMA, Quote, QuoteStore, now_ms
    from evoquant.report import encoded
    from evoquant.studio2 import Studio2

    data=sample()
    data["company"].update(symbol="600000.SH",exchange="SSE")
    report=analyze_company(data)
    q=Quote("local:fixture","CN_A","600000","CNY",100000,0,"9","8","10")
    cache=QuoteStore.create(tmp_path/"local.sqlite")
    missing=company_quote_context(report,cache,"local:fixture",clock=lambda:100100)
    assert missing["status"]["quote"] is None
    cache.ingest_local(q,clock=lambda:100100)
    context=company_quote_context(report,cache,"local:fixture",clock=lambda:100101)
    assert context["status"]["quote"]["last"]=="9"
    assert context["historic_metrics_changed"] is False and context["network_calls"]==0
    assert report==analyze_company(data) and report["market"]["close_price"]==6
    wrong=copy.deepcopy(report)
    wrong["company"]["exchange"]="SZSE"
    with pytest.raises(ValueError,match="same mainboard"):
        company_quote_context(wrong,cache,"local:fixture")
    ui=Studio2(tmp_path/"work")
    batch=tmp_path/"batch.json"
    batch.write_bytes(encoded({"schema":BATCH_SCHEMA,"quotes":[asdict(replace(q,source_time_ms=now_ms()-100))]}))
    token=ui._tools._register_selection("quote-import-batch","quote_batch",batch)["token"]
    assert ui.run_action("quote-import-batch",{"quote_batch":token})["ok"]
    company=tmp_path/"company.json"
    company.write_bytes(encoded(data))
    token=ui._tools._register_selection("company-analysis","company_input",company)["token"]
    out=ui.run_action("company-analysis",{"company_input":token,"company_quote_cache":"default",
                                         "company_quote_provider":"local:fixture"})
    assert out["ok"],out
    assert any(r.get("最新价")=="9" for r in out["result"]["rows"])
    assert not ui.run_action("company-analysis",{"company_input":token,"company_quote_cache":"../x",
                                                 "company_quote_provider":"local:fixture"})["ok"]
