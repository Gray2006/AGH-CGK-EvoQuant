"""Budgeted, training-only CGK sweep for the offline quote replay."""

import json
from dataclasses import asdict
from decimal import Decimal as D

from .cgk_compat import require_supported
from .report import digest, encoded
from .seconds import replay

SCHEMA = "evoquant.seconds-learning/1"


def _split(raw, train_rows):
    lines = raw.decode("utf-8-sig").splitlines()
    if type(train_rows) is not int or not 100 <= train_rows <= len(lines) - 101 or len(lines) > 250001:
        raise ValueError("训练与留出区各需至少 100 行，总计最多 25 万行")
    times = []
    symbol = None
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) != 6 or len(cells[0]) != 13 or not cells[0].isascii() or not cells[0].isdigit():
            raise ValueError("需要未加引号的标准毫秒报价 CSV")
        t = int(cells[0])
        if times and (times[-1] >= t or cells[1] != symbol):
            raise ValueError("行情必须单品种且严格递增")
        symbol = cells[1]
        times.append(t)
    stop = times[train_rows - 1]
    start = next((i for i, t in enumerate(times) if t > stop + 35000), len(times))
    if len(times) - start < 100:
        raise ValueError("隔离 35 秒后留出样本不足 100 行")

    def segment(rows):
        return ("\n".join([lines[0], *rows]) + "\n").encode()

    return segment(lines[1 : train_rows + 1]), segment(lines[start + 1 :]), stop, times[start]


def _measure(raw, case, latency, fee):
    result = replay(raw, latency, fee, **case)
    return {
        "net": str(D(result["marked_equity"]) - 10000),
        "fills": len(result["fills"]),
        "stopped": result["risk_stop"],
        "open_position": bool(D(result["position"])),
    }


def _gate(pair):
    for item in pair:
        if item["stopped"]:
            return "风险停机"
        if item["fills"] < 10:
            return "成交不足"
        if item["open_position"]:
            return "期末未平"
        if D(item["net"]) <= 0:
            return "扣费后未盈利"
    return "通过"


def learn(raw, db, *, train_rows=14000, budget=4, latency_ms=1000, taker_bps=1):
    try:
        from agh_cgk import __version__
        from agh_cgk.experiments import Design, contrasts
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("请安装项目支持的 CGK 运行时") from exc
    require_supported(__version__)
    if type(budget) is not int or not 0 <= budget <= 12:
        raise ValueError("预算必须为整数 0–12")
    if (
        type(taker_bps) is not int
        or not 1 <= taker_bps <= 50
        or type(latency_ms) is not int
        or not 1 <= latency_ms <= 5000
    ):
        raise ValueError("手续费或延迟无效")
    train, test, last, first = _split(raw, train_rows)
    settings = {"schema": SCHEMA, "train_sha256": digest(train), "latency_ms": latency_ms, "taker_bps": taker_bps}
    scope = digest(encoded(settings))
    project = "evoquant:seconds:" + scope
    if db.is_symlink() or (db.exists() and not db.is_file()) or (not budget and not db.exists()):
        raise ValueError("需要有效本地学习账本")
    ledger = TaskLedger(db)
    design = Design((("pressure", (50, 65, 80)), ("holding", (0, 3, 10, 30))))
    new = 0

    def assess(data, case):
        return [_measure(data, case, latency_ms, fee) for fee in (taker_bps, 2 * taker_bps)]

    def recall(case):
        fact = ledger.recall(project, design.sample(scope, case), "metrics", as_of=0)
        if fact is None:
            return None
        if fact.source != digest(encoded([scope, case, fact.value])):
            raise ValueError("学习记录核验失败")
        return json.loads(fact.value)

    def evaluate(case):
        nonlocal new
        pair = recall(case)
        if pair is None:
            pair = assess(train, case)
            payload = json.dumps(pair, separators=(",", ":"))
            ledger.remember(
                project,
                Fact(design.sample(scope, case), "metrics", payload, digest(encoded([scope, case, payload])), 0),
            )
            new += 1
        return _gate(pair) == "通过"

    effects = ledger.experiment(project, "quote-screen", "seconds-v1", scope, design, evaluate, budget=budget)
    trials = []
    observed = {}
    for case in design.cases():
        pair = recall(case)
        if pair is not None:
            observed[design.sample(scope, case)] = _gate(pair) == "通过"
            trials.append({**case, "base": pair[0], "stress": pair[1], "gate": _gate(pair)})
    complete = all(e.missing == 0 for e in effects)
    if complete and (len(trials) != 12 or effects != contrasts(design, scope, observed)):
        raise ValueError("CGK 实验记录与训练指标不一致")
    report = {
        **settings,
        "source_sha256": digest(raw),
        "train_rows": train_rows,
        "test_rows": test.count(b"\n") - 1,
        "symbol": train.splitlines()[1].split(b",")[1].decode(),
        "cgk_version": __version__,
        "train_last_ms": last,
        "test_first_ms": first,
        "trials": trials,
        "new_trials": new,
        "complete": complete,
        "effects": [asdict(e) for e in effects],
        "decision": "待完成",
        "model_calls": 0,
        "automatic_deployment": False,
    }
    if not complete:
        return report
    eligible = [t for t in trials if t["gate"] == "通过"]
    best = max(eligible, key=lambda t: min(D(t["base"]["net"]), D(t["stress"]["net"])), default=None)
    selected = {k: best[k] for k in ("pressure", "holding")} if best else None
    report.update(
        decision="模拟候选" if best else "空仓", selected=selected, control=assess(test, {"pressure": 50, "holding": 0})
    )
    if selected:
        report["holdout"] = assess(test, selected)
        report["holdout_gate"] = _gate(report["holdout"])
        if report["holdout_gate"] != "通过":
            report["decision"] = "留出失败 · 不晋级"
    return report
