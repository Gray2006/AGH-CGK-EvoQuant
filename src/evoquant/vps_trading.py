"""Loopback-only VPS control for a single preconfigured OKX strategy."""

import argparse
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .okx_execution import INSTRUMENTS, OKX, Strategy, check
from .strategy_pool import PROFILES

ROUTE = "/v1/evo/"
TOKEN = re.compile(r"[A-Za-z0-9._~-]{32,256}")


class Controller:
    def __init__(self, strategy, enabled):
        check(strategy.api.mode == "demo", "本版本仅支持模拟盘")
        self.strategy = strategy
        self.enabled = enabled
        self.running = False
        self.problem = False
        self.challenge = secrets.token_urlsafe(24)
        self.next_run = 0

    def tick(self):
        check(self.strategy.api.mode == "demo", "本版本仅支持模拟盘")
        if self.running and time.monotonic() >= self.next_run:
            try:
                self.strategy.cycle()
            except Exception:  # noqa: BLE001 - never expose exchange credentials or server errors
                self.running = False
                self.problem = True
            self.next_run = time.monotonic() + 15

    def handle(self, action, challenge):
        check(self.strategy.api.mode == "demo", "本版本仅支持模拟盘")
        if action == "pause":
            self.running = False
            self.challenge = secrets.token_urlsafe(24)
        elif action == "start":
            check(self.enabled and secrets.compare_digest(challenge, self.challenge), "未授权")
            if not self.running:
                self.challenge = secrets.token_urlsafe(24)
                self.problem = False
                self.running = True
                self.next_run = 0
                self.tick()
        elif action == "status":
            if not self.running:
                self.strategy.snapshot()
        else:
            raise ValueError("未知操作")
        return {
            "schema": "evo.trading/1",
            **self.strategy.profile,
            **self.strategy.info,
            "enabled": self.enabled,
            "running": self.running,
            "problem": self.problem,
            "pending": bool(self.strategy.state["pending"]),
            "challenge": self.challenge,
        }


def server(controller, token, port):
    check(TOKEN.fullmatch(token), "需要独立的控制令牌，至少 32 位")
    mode = controller.strategy.api.mode
    check(mode == "demo", "本版本仅支持模拟盘")

    class Service(HTTPServer):
        def service_actions(self):
            controller.tick()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def log_message(self, *args):
            pass

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()):
                return self.send_error(401)
            if self.headers.get("X-Evo-Mode") != mode or self.path not in {
                ROUTE + a for a in ("status", "start", "pause")
            }:
                return self.send_error(409)
            try:
                result = controller.handle(self.path[len(ROUTE) :], self.headers.get("X-Evo-Session", ""))
                data = json.dumps(result).encode()
            except Exception:  # noqa: BLE001 - never expose exchange credentials or server errors
                return self.send_error(422)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Service(("127.0.0.1", port), Handler)


class Connections:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()

    def request(self, mode, action, origin="", token="", confirm=""):
        if mode != "demo":
            return {"ok":False,"error":"本版本实盘入口未开放"}
        with self.lock:
            try:
                check(
                    mode == "demo" and action in ("connect", "quick", "status", "start", "pause", "forget"),
                    "无效操作",
                )
                if action == "forget":
                    self.sessions.pop(mode, None)
                    return {"ok": True}
                if action in ("connect", "quick"):
                    check(
                        TOKEN.fullmatch(token) and re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?", origin),
                        "无效地址或令牌",
                    )
                    dest = urlsplit(origin)
                    check(dest.scheme == "https" or dest.hostname == "127.0.0.1", "仅支持 HTTPS")
                    check(dest.hostname and (dest.port is None or dest.port > 0), "无效端口")
                    session = (dest, token, "")
                    result = self._send(session, mode, "status")
                    self.sessions[mode] = (dest, token, result.pop("challenge"))
                    if action == "quick":
                        return self._command(mode, "start")
                else:
                    return self._command(mode, action)
                return {"ok": True, "data": result}
            except Exception:  # noqa: BLE001 - never expose exchange credentials or server errors
                return {
                    "ok": False,
                    "error": "未能确认 VPS 状态。请核对地址、证书、模式、令牌及交易所账户。操作可能已生效，请刷新核对。",
                }

    def _command(self, mode, action):
        dest, token, challenge = self.sessions[mode]
        result = self._send((dest, token, challenge), mode, action)
        self.sessions[mode] = (dest, token, result.pop("challenge"))
        return {"ok": True, "data": result}

    def _send(self, session, mode, action):
        check(mode == "demo", "本版本仅支持模拟盘")
        dest, token, challenge = session
        connection = HTTPSConnection if dest.scheme == "https" else HTTPConnection
        con = connection(dest.hostname, dest.port, timeout=30)
        try:
            con.request(
                "POST",
                ROUTE + action,
                body=b"",
                headers={"Authorization": "Bearer " + token, "X-Evo-Mode": mode, "X-Evo-Session": challenge},
            )
            response = con.getresponse()
            check(response.status == 200 and response.headers.get_content_type() == "application/json", "服务不可用")
            result = json.loads(response.read(16384))
            check(
                result["schema"] == "evo.trading/1"
                and result["mode"] == mode
                and result["instrument"] in INSTRUMENTS
                and type(result["running"]) is bool
                and re.fullmatch(r"[a-zA-Z0-9_-]{32}", result["challenge"]),
                "模式不符",
            )
            return result
        finally:
            con.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("demo",), default="demo")
    parser.add_argument("--instrument", choices=INSTRUMENTS, required=True)
    parser.add_argument("--amount", required=True)
    parser.add_argument("--budget", required=True)
    parser.add_argument("--reserve-pct", default="20", help="预留 USDT 权益百分比")
    parser.add_argument("--allocation-pct", default="25", help="单笔占 USDT 权益上限百分比")
    parser.add_argument("--slippage-bps", default="2", help="单边滑点基点")
    parser.add_argument("--min-net-bps", default="5", help="扣费后动量门槛基点")
    parser.add_argument("--fee-budget", help="累计手续费开仓阈值 (USDT)")
    parser.add_argument("--shorts", action="store_true")
    parser.add_argument("--native-stop", action="store_true")
    parser.add_argument("--pool-profile", choices=PROFILES)
    parser.add_argument("--max-leverage", type=lambda x: x if x == "auto" else int(x), default=1)
    parser.add_argument("--enable-orders", action="store_true")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    strategy = Strategy(
        OKX(args.mode),
        args.db,
        args.instrument,
        args.amount,
        args.budget,
        args.max_leverage,
        pool_profile=args.pool_profile,
        shorts=args.shorts,
        native_stop=args.native_stop,
        fee_budget=args.fee_budget,
        reserve_pct=args.reserve_pct,
        allocation_pct=args.allocation_pct,
        slippage_bps=args.slippage_bps,
        min_net_bps=args.min_net_bps,
    )
    token = os.environ["EVO_CONTROL_" + args.mode.upper() + "_TOKEN"]
    with server(Controller(strategy, args.enable_orders), token, args.port) as http:
        http.serve_forever()


if __name__ == "__main__":
    main()
