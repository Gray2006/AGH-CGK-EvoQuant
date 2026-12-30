"""Read-only VPS feed and resumable, bounded local processing."""

import argparse
import hmac
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .briefing import LIMIT, assess, demo
from .report import digest, encoded

ROUTE = "/v1/brief"


def read_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("需要普通 JSON 快照文件")
    with path.open("rb") as f:
        return f.read(LIMIT + 1)


def _token():
    token = os.environ.get("EVO_VPS_TOKEN", "")
    if not re.fullmatch(r"[a-zA-Z0-9._~-]{24,256}", token):
        raise ValueError("请配置 EVO_VPS_TOKEN（24–256 位 URL 安全字符）")
    return "Bearer " + token


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("VPS 接口禁止重定向")


def fetch():
    origin = os.environ.get("EVO_VPS_ORIGIN", "").rstrip("/")
    dest = urlsplit(origin)
    if (
        not dest.hostname
        or dest.username is not None
        or dest.path
        or dest.query
        or dest.fragment
        or (dest.scheme != "https" and not (dest.scheme == "http" and dest.hostname == "127.0.0.1"))
    ):
        raise ValueError("EVO_VPS_ORIGIN 仅接受 HTTPS 服务地址或本机 127.0.0.1")
    req = Request(origin + ROUTE, headers={"Authorization": _token(), "Accept": "application/json"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=10) as r:
            if r.status != 200 or r.headers.get_content_type() != "application/json":
                raise ValueError("VPS 响应无效")
            return r.read(LIMIT + 1)
    except OSError as exc:
        raise ValueError("无法读取 VPS，请核对服务、证书与访问令牌") from exc


def server(path, port):
    auth = _token().encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != ROUTE:
                return self.send_error(404)
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), auth):
                return self.send_error(401)
            try:
                raw = read_file(path)
                assess(raw)
            except (ValueError, OSError, TypeError):
                return self.send_error(422)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return HTTPServer(("127.0.0.1", port), Handler)


def _save(path, raw):
    if path.is_symlink():
        raise ValueError("禁止重定向快照路径")
    if not path.exists():
        with TemporaryDirectory(dir=path.parent) as tmp:
            stage = Path(tmp) / "snapshot"
            stage.write_bytes(raw)
            stage.replace(path)
    if path.read_bytes() != raw:
        raise ValueError("缓存内容与摘要冲突")


def pack(raw, folder, calendar):
    """Combine a verified immutable history and a separately timed context."""
    from .history import verify_calendar, verify_history

    result, _ = assess(raw)
    if result["has_history"]:
        raise ValueError("请选择未携带行情的评估快照")
    manifest = verify_history(folder)
    checked = verify_calendar(folder, calendar)
    if (manifest["market"], manifest["instrument"]) != (result["market"], result["symbol"]):
        raise ValueError("行情与评估标的不一致")
    if manifest["as_of"] > result["as_of"]:
        raise ValueError("行情截止时间晚于评估")
    data = json.loads(raw.decode("utf-8-sig"))
    prices = (folder / "history.csv").read_bytes()
    sessions = calendar.read_bytes()
    if digest(prices) != manifest["history_sha256"] or digest(sessions) != checked["calendar_sha256"]:
        raise ValueError("打包期间输入发生变化")
    data["history"] = {
        "profile": json.loads((folder / "profile.json").read_bytes()),
        "csv": prices.decode(),
        "calendar": sessions.decode(),
        "revision": manifest["source"],
        "as_of": manifest["as_of"],
    }
    packed = encoded(data)
    assess(packed)
    return packed


def _probe(folder, profile, config, root, count, observed, evolve):
    from .daily_quality import daily_quality
    from .factor_exploration import exploration_catalog, explore, prepare
    from .market import parse_market

    # Generated canonical market.csv has one line per day. Reserve the last
    # 60 sessions plus a one-session gap before any CGK scope is constructed.
    lines = (folder / "market.csv").read_bytes().splitlines(keepends=True)[: observed + 1]
    if len(lines) < 144:
        raise ValueError("主动研究至少需要 143 个交易日")
    train = parse_market(b"".join(lines[:-61]), profile)
    quality = daily_quality(train.snapshot.bars, profile.market)
    if quality["issues"]:
        return {"quality": quality, "new_probes": 0, "blocked": True}
    mining = None
    if evolve:
        from .evolution import discover

        study, catalog, lineage = discover(train, config)
        payload = encoded(study)
        name = "mining-" + digest(payload) + ".json"
        _save(root / name, payload)
        mining = {
            "report": name,
            "candidates": study["candidate_count"],
            "parents": lineage,
            "training_backtests": study["training_backtests"] + study["comparator_backtests"],
        }
        if not catalog:
            return {
                "quality": quality,
                "new_probes": 0,
                "blocked": True,
                "mining": mining,
                "reason": "合格父代不足两组",
            }
    else:
        catalog = exploration_catalog()
    manifest, _, _ = prepare(train.snapshot, catalog, config, "market_profile", train)
    db = root / ("explore-" + manifest["scope_sha256"] + ".sqlite")
    result = explore(train.snapshot, catalog, db, config, source="market_profile", market=train, budget=count)
    return {
        "quality": quality,
        "blocked": False,
        "mining": mining,
        "provisional": result["provisional_selection"],
        "measured": len(result["probes"]),
        "rejected": sum(not r["eligible"] for r in result["probes"]),
        **{
            k: result[k]
            for k in (
                "new_probes",
                "remaining_candidates",
                "next_proposal",
                "training_receipt_sha256",
                "holdout_accessed",
            )
        },
    }


def event_windows(raw, data, completed=None):
    """Descriptive open-to-close change. Include expired events for historical review."""
    from bisect import bisect_right

    openings = [day[0] for day in data.sessions[:completed]]
    rows = []
    for event in json.loads(raw.decode("utf-8-sig"))["events"]:
        t = event["available"]
        i = bisect_right(openings, t)
        if i == 0 or i + 4 >= len(openings) or openings[i] >= event["expires"]:
            continue
        start, end = data.snapshot.bars[i], data.snapshot.bars[i + 4]
        if start.tradable and end.tradable:
            rows.append(
                {
                    "id": event["id"],
                    "title": event["title"],
                    "available": t,
                    "entry": str(start.day),
                    "exit": str(end.day),
                    "change_pct": float(round(100 * (end.close / start.open - 1), 3)),
                }
            )
    return sorted(rows, key=lambda x: x["available"], reverse=True)


def process(
    raw,
    root,
    *,
    sessions=0,
    budget=0,
    probes=0,
    continuous=False,
    online=False,
    target=None,
    evolve=False,
    paper_strategy="trend",
):
    from datetime import UTC, datetime

    from .market import _utc

    if online:
        source, history = assess(raw)
        if target and target != source["market"] + "/" + source["symbol"]:
            raise ValueError("在线标的与指定市场/代码不匹配，未执行任务")
        if isinstance(history, dict) and (sessions or budget or probes):
            import csv
            import io

            rows = csv.DictReader(io.StringIO(history["csv"]))
            last = max((_utc(row["close_at"]) for row in rows), default=None)
            if last is None or (datetime.now(UTC) - last).days >= 7:
                raise ValueError("在线行情已有至少 7 天未更新，请改用本地快照复验")
        age = (datetime.now(UTC) - _utc(source["as_of"])).total_seconds()
        if age > 3600:
            raise ValueError("在线快照已超过 60 分钟，请更新数据或使用本地复验")
    result = _process(
        raw,
        root,
        sessions=sessions,
        budget=budget,
        probes=probes,
        continuous=continuous,
        evolve=evolve,
        paper_strategy=paper_strategy,
    )
    result["online"] = online
    if online:
        result["feed_age_seconds"] = int(age)
    from .research_review import render_text

    text_report = render_text(result)
    result["text_report"] = "review-" + digest(text_report) + ".txt"
    _save(root / result["text_report"], text_report)
    payload = encoded(result)
    name = "review-" + digest(payload) + ".json"
    _save(root / name, payload)
    result["report_file"] = name
    return result


def _process(raw, root, *, sessions=0, budget=0, probes=0, continuous=False, evolve=False, paper_strategy="trend"):
    """Neither contextual scores nor news may select a strategy or change an order."""
    result, bundle = assess(raw)
    if type(probes) is not int or not 0 <= probes <= 16:
        raise ValueError("主动研究预算应为 0..16")
    if type(sessions) != int or not 0 <= sessions <= 256 or type(budget) != int or not 0 <= budget <= 32:
        raise ValueError("预算超出限制")
    if root.is_symlink():
        raise ValueError("禁止重定向工作区")
    root.mkdir(exist_ok=True, parents=True)
    _save(root / (result["sha256"] + ".json"), raw)
    if not sessions and not budget and not probes and not result["has_history"]:
        return result
    if not isinstance(bundle, dict) or set(bundle) - {"as_of"} != {"profile", "csv", "calendar", "revision"}:
        raise ValueError("推进模拟或学习需要完整 history 数据包")
    if not all(isinstance(bundle[k], str) for k in ("csv", "calendar", "revision")):
        raise ValueError("行情、日历和修订号必须为文本")
    from .engine import Config, Strategy
    from .history import CSVSource, import_history, verify_calendar
    from .history_paper import prepare_history, run_history
    from .market import _utc, load_market, load_profile

    history_time = bundle.get("as_of", result["as_of"])
    if not isinstance(history_time, str) or _utc(history_time) > _utc(result["as_of"]):
        raise ValueError("行情截止时间晚于评估")

    with TemporaryDirectory(dir=root) as tmp:
        base = Path(tmp)
        for key in ("csv", "calendar"):
            (base / key).write_bytes(bundle[key].encode())
        (base / "profile").write_bytes(encoded(bundle["profile"]))
        profile = load_profile(base / "profile")
        if (profile.market, profile.instrument) != (result["market"], result["symbol"]):
            raise ValueError("公司与行情标的不匹配")
        cache = root / "history"
        if cache.is_symlink():
            raise ValueError("禁止重定向历史目录")
        folder = import_history(CSVSource(bundle["revision"], base / "csv"), profile, history_time, cache)
        config = Config(fee_bps="0", fee_fixed=profile.fixed_fee)
        args = {"calendar": base / "calendar", "config": config, "strategy": Strategy(paper_strategy)}
        verify_calendar(folder, base / "calendar")
        data = load_market(folder / "market.csv", profile)
        if sessions:
            plan = prepare_history(folder, **args)
            key = "continuous-" + digest(encoded([profile.market, profile.instrument])) if continuous else plan.binding
            paper = run_history(
                folder, root / (key + ".sqlite"), create=True, max_sessions=sessions, continuous=continuous, **args
            )
            result["paper"] = {
                k: paper[k]
                for k in ("binding", "completed_sessions", "new_sessions", "fills", "last_session", "observed_quality")
            }
            result["paper"]["continuous"] = continuous
            result["paper"]["strategy"] = paper_strategy
            if paper_strategy == "buffered":
                sim = plan.market_run["result"]
                result["paper"]["protection"] = sim["curve"][paper["completed_sessions"] - 1]["protection"]
                result["paper"]["recent_orders"] = [
                    r for r in sim["orders"] if r["date"] <= paper["last_session"]["date"]
                ][-12:]
                result["paper"]["recent_fills"] = [
                    r for r in sim["fills"] if r["date"] <= paper["last_session"]["date"]
                ][-12:]
            result["paper"]["total_sessions"] = len(plan.days)
            completed = paper["completed_sessions"]
            past, _ = assess(raw, through=paper["last_session"]["history_available_at"])
            result = {**past, "paper": result["paper"]}
            if completed < len(data.snapshot.bars):
                from .market import parse_market

                lines = (folder / "market.csv").read_bytes().splitlines(keepends=True)
                if completed >= 2:
                    data = parse_market(b"".join(lines[: completed + 1]), profile)
        observed = completed if sessions else len(data.snapshot.bars)
        result["history_id"] = folder.name
        result["observed_sessions"] = observed
        if budget and not 201 <= observed <= 620:
            result["learning_wait"] = "策略族训练需 201 至 620 日，预算未使用"
            budget = 0
        if probes and observed < 143:
            result["probe_wait"] = "主动探索需 143 日，预算未使用"
            probes = 0
        if budget:
            from .daily_quality import daily_quality
            from .factor_family import default_catalog
            from .factor_learning import learn_family_training
            from .research_review import robustness
            from .strategy_research import expression_study

            report = expression_study(
                data.snapshot, default_catalog(), config, source="market_profile", market=data, robust=True, family=True
            )

            checks = [report]
            if observed >= 205:
                stress = expression_study(
                    data.snapshot,
                    default_catalog(),
                    config,
                    source="market_profile",
                    market=data,
                    robust=True,
                    family=True,
                    gap=5,
                )
                checks.append(stress)
                extra = encoded(stress)
                _save(root / ("family-" + digest(extra) + ".json"), extra)
            result["robustness"] = robustness(checks)
            quality = daily_quality(data.snapshot.bars, profile.market)
            if quality["issues"]:
                result["robustness"]["status"] = "行情待复核"
                result["robustness"]["issues"] = quality["issues"]
            study = encoded(report)
            _save(root / ("family-" + digest(study) + ".json"), study)
            receipt = learn_family_training(data.snapshot, report, root / "training.sqlite", market=data, budget=budget)
            result["learning"] = {
                k: receipt[k]
                for k in ("new_training_receipts", "remaining_budget", "complete", "quality_blocked_folds")
            }
            result["learning"]["report_sha256"] = digest(study)
        if probes:
            result["exploration"] = _probe(folder, profile, config, root, probes, observed, evolve)
        result["event_windows"] = event_windows(raw, data, result.get("paper", {}).get("completed_sessions"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve", "run", "demo", "pack"])
    parser.add_argument("--file", type=Path)
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--calendar", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--root", type=Path, default=Path("runs/vps-feed"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--continuous", action="store_true")
    parser.add_argument("--sessions", type=int, default=0)
    parser.add_argument("--budget", type=int, default=0)
    parser.add_argument("--evolve", action="store_true")
    parser.add_argument("--paper-strategy", choices=("trend", "buffered"), default="trend")
    parser.add_argument("--probes", type=int, default=0)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval", type=int, default=60)
    a = parser.parse_args()
    if a.command == "demo":
        print(demo().decode())
        return
    if a.command == "pack":
        if not (a.file and a.folder and a.calendar and a.out):
            parser.error("--file --folder --calendar --out required")
        packed = pack(read_file(a.file), a.folder, a.calendar)
        with a.out.open("xb") as target:
            target.write(packed)
        return
    if a.command == "serve":
        if not a.file:
            parser.error("--file required")
        with server(a.file, a.port) as http:
            http.serve_forever()
        return
    if not 1 <= a.cycles <= 1440 or not 10 <= a.interval <= 86400:
        parser.error("cycles 1..1440, interval 10..86400 seconds")
    target = None
    for n in range(a.cycles):
        if (a.root / "PAUSE").exists():
            break
        raw = read_file(a.file) if a.file else fetch()
        if not a.file and not target:
            meta, _ = assess(raw)
            target = meta["market"] + "/" + meta["symbol"]
        print(
            json.dumps(
                process(
                    raw,
                    a.root,
                    sessions=a.sessions,
                    budget=a.budget,
                    probes=a.probes,
                    continuous=a.continuous,
                    online=not a.file,
                    target=target,
                    evolve=a.evolve,
                    paper_strategy=a.paper_strategy,
                ),
                ensure_ascii=False,
            ),
            flush=True,
        )
        if n + 1 < a.cycles:
            time.sleep(a.interval)


if __name__ == "__main__":
    main()
