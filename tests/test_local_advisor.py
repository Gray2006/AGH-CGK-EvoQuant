import json
from pathlib import Path

import pytest

from evoquant import local_advisor as local
from evoquant.financial_cognition import read
from evoquant.studio2 import Studio2

SAMPLE = Path(__file__).parents[1] / "examples/financial_cognition_synthetic.json"


def reply(payload):
    assert "UNKNOWN-FUTURE" not in str(payload)
    assert "expert_scores" in str(payload)
    proposal = {"question": "趋势是否持续？", "action": "request_backtest", "evidence_ids": ["p1"]}
    return {
        "model": local.MODEL,
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 200,
        "eval_count": 30,
        "message": {"content": json.dumps({"proposals": [proposal]})},
    }


def test_explicit_slow_route_only(tmp_path, monkeypatch):
    data = read(SAMPLE)
    calls = []
    monkeypatch.setattr(local, "_post", lambda p: calls.append(p) or reply(p))
    assert local.review(data, approved=True)["model_calls"] == 0
    data["risk"]["risk_budget_ok"] = False
    baseline = local.review(data)
    assert not calls
    path = tmp_path / "case.json"
    path.write_text(json.dumps(data))
    ui = Studio2(tmp_path)
    token = ui._tools._register_selection("local-review", "cognition_input", path)["token"]
    result = ui.run_action("local-review", {"cognition_input": token, "model_permission": "允许本机模型复核"})
    assert result["ok"], result
    report = result["result"]["data"]["report"]
    assert len(calls) == report["model_calls"] == 1
    assert report["numeric"] == baseline["numeric"]
    assert report["advisory"]["proposals"][0]["evidence_ids"] == ["p1"]
    assert not report["execution_enabled"] and not report["automatic_deployment"]


@pytest.mark.parametrize("failure", ["future", "tokens", "timeout", "action", "empty", "truncated"])
def test_reject(monkeypatch, failure):
    def bad(payload):
        result = reply(payload)
        if failure == "timeout":
            raise TimeoutError
        if failure == "tokens":
            result["prompt_eval_count"] = 8192
        if failure == "truncated":
            result["done"] = False
        result["message"]["content"] = (
            result["message"]["content"]
            .replace('"p1"', {"future": '"future"', "empty": ""}.get(failure, '"p1"'))
            .replace("request_backtest", "trade" if failure == "action" else "request_backtest")
        )
        return result

    monkeypatch.setattr(local, "_post", bad)
    data = read(SAMPLE)
    data["risk"]["risk_budget_ok"] = False
    report = local.review(data, approved=True)
    assert report["status"] == "unavailable_or_rejected" and report["model_calls"] == 1
    assert report["advisory"] is None and not report["execution_enabled"]


def test_http_wire_and_redirect_refusal(monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    requests = []
    connection = local.HTTPConnection

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, payload["model"]))
            body = json.dumps(reply(payload)).encode()
            self.send_response(200 if len(requests) == 1 else 307)
            self.send_header("Location", "/forbidden")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:

        def loopback(host, port, timeout):
            assert (host, port) == ("127.0.0.1", 11434)
            return connection(host, server.server_port, timeout=timeout)

        monkeypatch.setattr(local, "HTTPConnection", loopback)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            data = read(SAMPLE)
            data["risk"]["risk_budget_ok"] = False
            assert local.review(data, approved=True)["reported_tokens"] == 230
            assert local.review(data, approved=True)["status"] == "unavailable_or_rejected"
            assert requests == [("/api/chat", local.MODEL)] * 2
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("question", ["专家存在分歧。是否增加风险预算？", "专家分歧如何解释？", "趋势肯定会持续"])
def test_reject_unsupported_premise(monkeypatch, question):
    def answer(payload):
        response = reply(payload)
        body = json.loads(response["message"]["content"])
        body["proposals"][0]["question"] = question
        response["message"]["content"] = json.dumps(body)
        return response

    monkeypatch.setattr(local, "_post", answer)
    data = read(SAMPLE)
    data["risk"]["risk_budget_ok"] = False
    result = local.review(data, approved=True)
    assert result["status"] == "unavailable_or_rejected"
    assert result["numeric"] == local.review(data)["numeric"]
