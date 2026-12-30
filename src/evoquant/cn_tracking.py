"""Forward observations of frozen A-share lists, never execution returns."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from statistics import fmean

from .cgk_compat import require_supported
from .report import digest, encoded

HORIZONS = (1, 3, 5, 10)
FACTORS = ("score", "momentum5", "volume_ratio")


def observe(path):
    if path[0] is None:
        return {"status": "首日缺失或停牌"}
    entry, _, upper = path[0]
    if upper and entry >= upper - 1e-8:
        return {"status": "开盘封板"}
    peak = entry
    dd = 0.0
    for bar in path:
        if bar is None:
            return {"status": "行情不完整"}
        close = bar[1]
        peak = max(peak, close)
        dd = max(dd, 1 - close / peak)
    return {"status": "已观察", "entry": entry, "close": close, "return": close / entry - 1, "drawdown": dd}


def remember(db, scope, rows):
    try:
        from agh_cgk import __version__
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError:
        return "未安装 CGK"
    try:
        require_supported(__version__)
    except ValueError:
        return "CGK 版本不匹配"
    ledger = TaskLedger(db)
    project = "evoquant:cn-daily:" + scope
    for row in rows:
        at = int(datetime.fromisoformat(row["checked"]).timestamp())
        key = digest(encoded([row[k] for k in ("session", "phase", "symbol", "horizon")]))
        payload = json.dumps(
            [row.get(k) for k in ("session", "phase", "symbol", "horizon", "status", "return", "drawdown", *FACTORS)],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        source = digest(encoded(row))
        prior = ledger.recall(project, key, "forward", as_of=at)
        if prior is None:
            ledger.remember(project, Fact(key, "forward", payload, source, at))
        elif prior.value != payload or prior.source != source:
            raise ValueError("CGK 跟踪记录不一致")
    return "CGK 已记忆" if rows else "暂无到期记录"


def shadow(rows):
    # Compare one winner per factor per issuance, counting each day once.
    groups = {}
    for row in rows:
        if row["horizon"] == 5:
            groups.setdefault(row["session"], []).append(row)
    samples = []
    validation = []
    running = dict.fromkeys(FACTORS, 0.0)
    matured = 0

    def weights(n):
        raw = {k: 1 + max(-0.2, min(0.2, 10 * running[k] / n)) for k in FACTORS}
        return {k: v / sum(raw.values()) for k, v in raw.items()}

    for issued, group in sorted(groups.items()):
        if len(group) < 2 or any("return" not in r for r in group):
            continue
        baseline = fmean(r["return"] for r in group)
        gains = {k: fmean(r["return"] for r in group if r[k] == max(x[k] for x in group)) - baseline for k in FACTORS}
        # Never fit with labels from the open forward window, even at the same close.
        while matured < len(samples) and samples[matured][0] < issued:
            for k in FACTORS:
                running[k] += samples[matured][1][k]
            matured += 1
        if matured >= 20:
            prior = weights(matured)
            validation.append(sum(prior[k] * gains[k] for k in FACTORS) - gains["score"])
        samples.append((group[0]["maturity"], gains))
    for _, gains in samples[matured:]:
        for k in FACTORS:
            running[k] += gains[k]
    return {
        "days": len(samples),
        "weights": weights(len(samples)) if len(samples) >= 20 else None,
        "validation_days": len(validation),
        "vs_score": fmean(validation) if validation else None,
    }


def track(folder, calendar, result, closes, count):
    """Persist one issuance or end-of-day observation per phase and source."""
    folder.mkdir(parents=True, exist_ok=True)
    day = result["session"]
    phase = result["phase"]
    end = calendar.index(day)
    checked = result["checked"]
    scope = digest(encoded([result[k] for k in ("scope", "dataset", "source", "roster_source")] + [count]))
    path = folder / "forward.sqlite"
    cgk = folder / "forward-cgk.sqlite"
    if folder.is_symlink() or path.is_symlink() or cgk.is_symlink():
        raise ValueError("跟踪账本路径无效")
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS lists(scope,day,phase,stamp,payload,PRIMARY KEY(scope,day,phase))")
        db.execute("CREATE TABLE IF NOT EXISTS marks(scope,day,symbol,prices,PRIMARY KEY(scope,day,symbol))")
        db.execute(
            "CREATE TABLE IF NOT EXISTS outcomes(scope,day,phase,symbol,horizon,maturity,stamp,payload,PRIMARY KEY(scope,day,phase,symbol,horizon))"
        )
        payload = encoded([result["inputs"], result["candidates"], calendar[max(0, end - 10) : end + 1]])
        db.execute("INSERT OR IGNORE INTO lists VALUES(?,?,?,?,?)", (scope, day, phase, checked, payload))
        stamp, original = db.execute(
            "SELECT stamp,payload FROM lists WHERE scope=? AND day=? AND phase=?", (scope, day, phase)
        ).fetchone()
        if original != payload or stamp > checked:
            raise ValueError("已冻结的出票或交易日历发生变化")
        if phase == "盘后":
            for issued, label, raw in db.execute(
                "SELECT day,phase,payload FROM lists WHERE scope=? AND day BETWEEN ? AND ? AND stamp<=?",
                (scope, calendar[max(0, end - 10)], day, checked),
            ):
                inputs, candidates, prefix = json.loads(raw)
                idx = calendar.index(issued)
                if prefix != calendar[max(0, idx - 10) : idx + 1]:
                    raise ValueError("跟踪交易日历发生变化")
                start = idx + int(label == "盘后")
                horizon = end - start + 1
                if not 1 <= horizon <= 10:
                    continue
                for item in candidates:
                    symbol = item["symbol"]
                    bar = closes.get(symbol)
                    prices = [bar.opening, bar.close, bar.upper] if bar else None
                    db.execute("INSERT OR IGNORE INTO marks VALUES(?,?,?,?)", (scope, day, symbol, encoded(prices)))
                    if horizon not in HORIZONS:
                        continue
                    marks = dict(
                        db.execute(
                            "SELECT day,prices FROM marks WHERE scope=? AND symbol=? AND day BETWEEN ? AND ?",
                            (scope, symbol, calendar[start], day),
                        )
                    )
                    values = [json.loads(marks[d]) if d in marks else None for d in calendar[start : end + 1]]
                    row = {
                        **item,
                        "reference_close": item["close"],
                        "session": issued,
                        "phase": label,
                        "horizon": horizon,
                        "maturity": day,
                        "checked": stamp,
                        "origin": digest(encoded(inputs)),
                        **observe(values),
                    }
                    db.execute(
                        "INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?,?,?,?)",
                        (scope, issued, label, symbol, horizon, day, stamp, encoded(row)),
                    )
        rows = [
            json.loads(raw)
            for (raw,) in db.execute(
                "SELECT payload FROM outcomes WHERE scope=? AND maturity<=? AND stamp<=? ORDER BY maturity,day,phase,symbol,horizon",
                (scope, day, checked),
            )
        ]
        issued_lists = [
            (d, label, len(json.loads(raw)[1]))
            for d, label, raw in db.execute(
                "SELECT day,phase,payload FROM lists WHERE scope=? AND day<=? AND stamp<=?", (scope, day, checked)
            )
        ]
    today = [r for r in rows if r["maturity"] == day]
    memory = remember(cgk, scope, today)
    summary = []
    learning = {}
    indexes = {d: i for i, d in enumerate(calendar)}
    if any(d not in indexes for d, _, _ in issued_lists):
        raise ValueError("交易日历缺少历史出票日")
    for label in ("盘前", "盘后"):
        sample = [r for r in rows if r["phase"] == label]
        learning[label] = shadow(sample)
        for h in HORIZONS:
            group = [r for r in sample if r["horizon"] == h]
            valid = [r for r in group if "return" in r]
            expected = sum(
                size
                for d, l, size in issued_lists
                if l == label and indexes[d] + h - int(l == "盘前") <= end - int(phase == "盘前")
            )
            total = sum(size for _, l, size in issued_lists if l == label)
            summary.append(
                {
                    "phase": label,
                    "horizon": h,
                    "n": len(valid),
                    "missing": expected - len(valid),
                    "skipped": expected - len(group),
                    "pending": total - expected,
                    "mean": fmean(r["return"] for r in valid) if valid else None,
                    "win": fmean(r["return"] > 0 for r in valid) if valid else None,
                    "worst": max((r["drawdown"] for r in valid), default=None),
                }
            )
    return {"summary": summary, "memory": memory, "shadow": learning, "today": today}
