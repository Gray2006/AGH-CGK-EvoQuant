"""Explicit integration check with an installed local model and synthetic inputs only."""

import json
import re
from http.client import HTTPConnection
from pathlib import Path

from evoquant.financial_cognition import read
from evoquant.local_advisor import MODEL, review


def run():
    connection = HTTPConnection("127.0.0.1", 11434, timeout=10)
    try:
        connection.request("GET", "/api/tags")
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("local model list unavailable")
        models = json.loads(response.read(1 << 20))["models"]
    finally:
        connection.close()
    model = next((m for m in models if m["name"] == MODEL), None)
    if not model or not re.fullmatch("[a-f0-9]{64}", model["digest"]):
        raise RuntimeError("requested model not installed")
    case = read(Path(__file__).with_name("financial_review_synthetic.json"))
    baseline = review(case)
    if baseline["model_calls"] or baseline["numeric"]["disposition"] != "abstain":
        raise RuntimeError("incorrect risk baseline")
    output = review(case, approved=True)
    if (
        output["model_calls"] != 1
        or output["status"] != "unverified_research_proposal"
        or output["numeric"] != baseline["numeric"]
        or output["execution_enabled"]
        or output["automatic_deployment"]
    ):
        raise RuntimeError("model integration failed or changed risk decision")
    proposals = output["advisory"]["proposals"]
    if not proposals or any(
        not re.search("[一-鿿]", item["question"])
        or not any(
            term in item["question"]
            for term in ("趋势", "上涨", "上升", "行业", "板块", "商品", "敞口", "暴露", "DEMO")
        )
        or "UNKNOWN-FUTURE" in item["question"]
        or not set(item["evidence_ids"]) <= {"p1", "s1", "s2"}
        for item in proposals
    ):
        raise RuntimeError("missing Chinese proposal or invalid evidence")
    return {"model_digest": model["digest"], "synthetic": True, "manual_quality_verified": False, "result": output}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
