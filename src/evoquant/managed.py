"""Append-only same-currency portfolio simulation, never a broker connection."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from .portfolio import _ratio, _simulate, load_portfolio
from .protection import TIERS
from .report import digest, encoded


def advance(path, journal, tier, sessions, *, gross_limit=None, single_limit=None, stop_limit=None, interval=None, include_nav=False):
    if tier not in TIERS or type(sessions) is not int or not 0 <= sessions <= 256:
        raise ValueError("托管档位或推进天数无效")
    if journal.is_symlink() or (not journal.exists() and not sessions):
        raise ValueError("需要已有模拟账本进行复验")
    m, assets, c, cap = load_portfolio(path)
    gross, per_asset, stop = map(D, TIERS[tier])
    if interval is not None:
        if type(interval) is not int or not 1 <= interval <= 60:
            raise ValueError("调仓间隔应为 1 至 60 天")
        m["rebalance_every"] = interval
    gross = min(gross, _ratio(gross_limit)) if gross_limit is not None else gross
    per_asset = min(per_asset, _ratio(single_limit)) if single_limit is not None else per_asset
    stop = min(stop, _ratio(stop_limit)) if stop_limit is not None else stop
    if min(gross, per_asset, stop) <= 0:
        raise ValueError("风险上限须为正数")
    c["max_allocation"] = min(gross, c["max_allocation"])
    c["max_drawdown"] = min(stop, c["max_drawdown"])
    cap = min(per_asset, cap, c["max_allocation"])
    limits = {"gross": str(c["max_allocation"]), "single": str(cap), "drawdown": str(c["max_drawdown"])}
    binding = digest(
        encoded(
            {
                "schema": "managed/1",
                "tier": tier,
                "limits": limits,
                "manifest": {
                    **m,
                    "assets": [{k: v for k, v in x.items() if k not in ("sha256", "csv")} for x in m["assets"]],
                },
            }
        )
    )
    journal.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(journal, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS managed (id INTEGER PRIMARY KEY CHECK(id=1), binding TEXT, n INTEGER, head TEXT)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS days (seq INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
        saved = db.execute("SELECT binding,n,head FROM managed").fetchone()
        if saved and binding != saved[0]:
            raise ValueError("组合策略、风险档位或账户约束发生变化，请使用独立账本")
        prior = saved[1] if saved else 0
        if prior != db.execute("SELECT count(*) FROM days").fetchone()[0] or prior > len(assets[0].snapshot.bars):
            raise ValueError("模拟历史缩短或账本不完整")
        end = min(prior + sessions, len(assets[0].snapshot.bars))
        if end < 2:
            raise ValueError("首次模拟至少推进两日")
        active = tuple(
            replace(a, snapshot=replace(a.snapshot, bars=a.snapshot.bars[:end]), weight=min(a.weight, cap))
            for a in assets
        )
        report = _simulate(m, active, c, cap, managed=tier)
        timeline = {day["date"]: {"state": day, "orders": [], "fills": []} for day in report["curve"]}
        for kind in ("fills", "orders"):
            for item in report[kind]:
                timeline[item["date"]][kind].append(item)
        head = binding
        for seq, day in enumerate(timeline.values(), 1):
            day["input"] = {}
            for asset in active:
                b = asset.snapshot.bars[seq - 1]
                day["input"][asset.symbol] = [str(b.open), str(b.close), b.volume, b.tradable]
            payload = encoded(day)
            head = digest(head.encode() + payload)
            if seq <= prior:
                if db.execute("SELECT payload FROM days WHERE seq=?", (seq,)).fetchone() != (payload,) or (
                    seq == prior and head != saved[2]
                ):
                    raise ValueError("已托管日期的行情或账本发生变化，拒绝追加")
            else:
                db.execute("INSERT INTO days VALUES (?,?)", (seq, payload))
        if end > prior:
            db.execute("INSERT OR REPLACE INTO managed VALUES (1,?,?,?)", (binding, end, head))
    last = report["curve"][-1]
    return {
        **({"nav_minor": [row["equity_minor"] for row in report["curve"]],
            "screen": next(({"date": row["date"], "scores": row["rotation_scores"]}
                            for row in reversed(report["curve"]) if "rotation_scores" in row), None)}
           if include_nav else {}),
        "schema": "evoquant.managed/1",
        "tier": tier,
        "currency": m["currency"],
        "limits": limits,
        "completed": end,
        "advanced": end - prior,
        "total": len(assets[0].snapshot.bars),
        "head": head,
        "metrics": report["metrics"],
        "last": last,
        "recent_orders": report["orders"][-15:],
        "recent_fills": report["fills"][-15:],
        "ledger_reconciled_sessions": report["ledger_reconciled_sessions"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--tier", choices=TIERS, required=True)
    parser.add_argument("--sessions", type=int, default=20)
    parser.add_argument("--gross-limit")
    parser.add_argument("--single-limit")
    parser.add_argument("--stop-limit")
    parser.add_argument("--rebalance", type=int)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval", type=int, default=60)
    a = parser.parse_args()
    if not 1 <= a.cycles <= 1440 or not 10 <= a.interval <= 86400:
        parser.error("invalid cycle limits")
    for n in range(a.cycles):
        if a.db.with_suffix(".pause").exists():
            break
        print(
            json.dumps(
                advance(
                    a.manifest,
                    a.db,
                    a.tier,
                    a.sessions,
                    gross_limit=a.gross_limit,
                    single_limit=a.single_limit,
                    stop_limit=a.stop_limit,
                    interval=a.rebalance,
                ),
                ensure_ascii=False,
            ),
            flush=True,
        )
        if n + 1 < a.cycles:
            time.sleep(a.interval)


if __name__ == "__main__":
    main()
