"""Prospective local simulation. No broker APIs, retroactive entries or order export."""

import argparse
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from . import market_sources
from .automatic_market import CANDIDATES, PREFERENCES
from .live_data import _NoRedirect, _unique_pairs
from .protection import TIERS
from .report import digest, encoded
from .session_clock import SessionClock

CN = timezone(timedelta(hours=8))
URL = "https://push2.eastmoney.com/api/qt/clist/get"
CAPITAL = 10_000_000
_LEGACY_CALENDAR = object()


def page(number):
    query = urlencode(
        {
            "pn": number,
            "pz": 100,
            "po": 0,
            "fid": "f12",
            "fltt": 2,
            "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
            "fields": "f2,f6,f12,f13,f14,f17,f18,f124",
        }
    )
    url = URL + "?" + query
    with build_opener(_NoRedirect()).open(
        Request(url, headers={"User-Agent": "EvoQuant-Research/1"}), timeout=8
    ) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("行情服务响应异常")
        raw = response.read(512001)
    if len(raw) > 512000:
        raise ValueError("行情响应过大")
    return json.loads(raw, object_pairs_hook=_unique_pairs, parse_float=Decimal)["data"]


def cents(x):
    if type(x) not in (Decimal, int) or not 0 < x <= 100000 or x * 100 != int(x * 100):
        raise ValueError("报价精度异常")
    return int(x * 100)


def scan(now):
    rows = {}
    total = None
    for i in range(1, 81):
        data = page(i)
        if total is None:
            total = data["total"]
        batch = data["diff"]
        if (
            type(total) is not int
            or not 3000 <= total <= 8000
            or total != data["total"]
            or not isinstance(batch, list)
            or len(batch) != min(100, total - len(rows))
        ):
            raise ValueError("沪深行情分页不完整")
        for item in batch:
            code = item["f12"]
            if not (
                isinstance(code, str)
                and code.isascii()
                and code.isdigit()
                and len(code) == 6
                and code not in rows
                and item["f13"] in (0, 1)
            ):
                raise ValueError("标的重复或代码异常")
            rows[code] = None
            if any(item[k] in (None, "-", 0) for k in ("f2", "f17", "f18", "f124", "f6")):
                continue
            stamp = datetime.fromtimestamp(item["f124"], CN)
            if stamp.date() != now.date() or stamp.hour < 15 or stamp > now:
                continue
            amount = int(item["f6"])
            name = item["f14"]
            if not isinstance(name, str) or len(name) > 32 or not 0 < amount < 10**14:
                raise ValueError("成交额或名称异常")
            rows[code] = [cents(item["f17"]), cents(item["f2"]), cents(item["f18"]), amount, name]
        if len(rows) == total:
            break
        time.sleep(0.25)
    valid = {k: v for k, v in rows.items() if v}
    if len(valid) < total * 0.90:
        raise ValueError("当日收盘覆盖率不足九成")
    return {"total": total, "rows": valid, "roster": sorted(rows)}


def recent_roster(db, now):
    """Use only an original complete roster. Never extend its lifetime by reuse."""
    cutoff = (now.date() - timedelta(days=7)).isoformat()
    for day, payload, checksum in db.execute(
        "SELECT day,payload,checksum FROM market WHERE day>=? AND day<? ORDER BY day DESC",
        (cutoff, now.date().isoformat()),
    ):
        if digest(payload) != checksum:
            raise ValueError("历史快照校验失败")
        snapshot = json.loads(payload)
        codes = snapshot.get("roster")
        if not codes:
            continue
        if (
            not isinstance(codes, list)
            or len(codes) != snapshot["total"]
            or not 3000 <= len(codes) <= 8000
            or len(set(codes)) != len(codes)
            or not all(market_sources.CODE.fullmatch(c) for c in codes)
        ):
            raise ValueError("历史名单无效")
        return codes
    return None


def fixed_snapshot(now, feed):
    rows = {}
    for symbol, name in CANDIDATES.items():
        quote = feed.poll(symbol)
        bar = quote.get("session", {})
        if bar.get("day") != now.date().isoformat() or not bar.get("previous"):
            raise ValueError("六股收盘数据不足")
        opening, close, previous = [cents(round(Decimal(bar[key]), 2)) for key in ("open", "close", "previous")]
        turnover = close * bar["volume"] // 100
        rows[symbol[:6]] = [opening, close, previous, turnover, name]
    return {"total": len(CANDIDATES), "rows": rows, "source": "fixed-six", "turnover": "close_times_volume"}


def portfolio_reference(now, feed, priority):
    """Independent checks may be partial. Never use these rows as a primary feed."""
    rows = {}
    deadline = time.monotonic() + 45
    for code in dict.fromkeys([*sorted(priority), *market_sources.SIX]):
        if time.monotonic() >= deadline:
            break
        if not market_sources.CODE.fullmatch(code):
            continue
        symbol = code + (".SS" if code.startswith("6") else ".SZ")
        try:
            bar = feed.poll(symbol)["session"]
            if bar["day"] == now.date().isoformat():
                rows[code] = [cents(round(Decimal(bar[key]), 2)) for key in ("open", "close")]
        except market_sources.ERRORS:
            continue
    return {"rows": rows}


def rank(rows, tier):
    eligible = []
    for code, (_, close, prev, amount, name) in rows.items():
        move = (close - prev) * 10000 // prev
        if amount < 100_000_000 or "ST" in name.upper() or "退" in name or abs(move) >= 950:
            continue
        if not 0 < move <= {"保守": 200, "均衡": 450, "积极": 800}[tier]:
            continue
        # Liquidity and distance from the tier's preferred daily move.
        score = min(amount // 10_000_000, 500) - abs(move - {"保守": 50, "均衡": 200, "积极": 450}[tier])
        eligible.append((-score, code))
    return [code for _, code in sorted(eligible)[:5]]


class HoldingUnavailable(ValueError):
    """Existing holdings cannot be marked with this snapshot."""


def settle(old, rows, product, weight):
    initial = CAPITAL * weight // 100
    cash = old["cash"] if old else initial
    positions = old["positions"].copy() if old else {}
    previous = old["equity"] if old else initial
    fees = 0
    fills = []
    for code in positions:
        if code not in rows or rows[code][2] != old["marks"][code]:
            raise HoldingUnavailable("持仓停牌、缺少行情或除权，暂停推进并保留原账本")
    plan = old["plan"] if old else {}
    for side in (-1, 1):
        for code in sorted(set(plan) | set(positions)):
            if code not in rows:
                continue
            opening, _, prev, _, _ = rows[code]
            if abs(opening - prev) * 100 >= prev * 9:
                continue
            held = positions.get(code, 0)
            change = plan.get(code, 0) - held
            if change * side <= 0:
                continue
            if side == 1:
                change = min(change, max(0, cash - 500) * 10000 // (opening * 10010) // 100 * 100)
            if not change:
                continue
            fee = max(500, (abs(change) * opening * (10 if side == 1 else 15) + 9999) // 10000)
            cash -= change * opening + fee
            fees += fee
            fills.append([code, change, opening, fee])
            positions[code] = held + change
    positions = {k: v for k, v in positions.items() if v}
    marks = {k: rows[k][1] for k in positions}
    equity = cash + sum(marks[k] * n for k, n in positions.items())
    if cash < 0 or equity <= 0:
        raise ValueError("模拟资金对账失败")
    peak = max(equity, old["peak"] if old else initial)
    tier = product
    if product == "动态择时":
        breadth = sum(r[1] > r[2] for r in rows.values()) / len(rows)
        tier = "积极" if breadth > 0.65 else "均衡" if breadth > 0.45 else "保守"
    gross, single, _ = map(Decimal, TIERS[tier])
    stopped = bool((old and old["stopped"]) or peak - equity >= peak * Decimal(TIERS[product][2]))
    selected = [] if stopped else rank(rows, tier)
    budget = int(min(gross / max(1, len(selected)), single) * equity)
    target = {k: budget // rows[k][1] // 100 * 100 for k in selected}
    return {
        "product": product,
        "tier": tier,
        "initial": initial,
        "equity": equity,
        "cash": cash,
        "positions": positions,
        "marks": marks,
        "plan": {k: v for k, v in target.items() if v},
        "peak": peak,
        "stopped": stopped,
        "pnl": equity - previous,
        "fees": fees,
        "fills": fills,
        "selected": selected,
    }


def advance(db, day, snapshot, preference):
    raw = encoded(snapshot)
    source = digest(raw)
    existing = db.execute("SELECT checksum FROM market WHERE day=?", (day,)).fetchone()
    if existing and existing[0] != source:
        raise ValueError("收盘快照发生修订，禁止覆盖")
    db.execute("INSERT OR IGNORE INTO market VALUES(?,?,?)", (day, raw, source))
    prior = history(db, preference)
    if prior and day <= prior[-1]["day"]:
        if day == prior[-1]["day"]:
            return prior
        raise ValueError("禁止回填已运营日期")
    old = prior[-1]["products"] if prior else {}
    products = {k: settle(old.get(k), snapshot["rows"], k, v) for k, v in PREFERENCES[preference].items()}
    state = {
        "day": day,
        "products": products,
        "source": source,
        "provider": snapshot.get("provider", "未记录"),
        "cross_checked": snapshot.get("cross_checked", 0),
        "health": snapshot.get("health", []),
        "count": len(snapshot["rows"]),
        "total": snapshot["total"],
        "equity": sum(p["equity"] for p in products.values()),
        "preference": preference,
        "previous": digest(encoded(prior[-1])) if prior else "",
    }
    exposed = {code for group in (old, products) for product in group.values() for code in product["positions"]}
    state["unverified_positions"] = sorted(exposed.difference(snapshot.get("verified_codes", ())))
    prediction = learn([*prior, state]).get("next_up")
    if prediction is not None:
        state["forecast"] = {"model": "nav-direction-v1", "up": prediction, "through": day}
        state["challenger"] = {
            "model": "direction-transition-v1",
            "up": transition_model([r["equity"] for r in [*prior, state]])[state["equity"] > prior[-1]["equity"]],
            "through": day,
        }
    data = encoded(state)
    db.execute("INSERT INTO nav VALUES(?,?,?,?)", (preference, day, data, digest(data)))
    return [*prior, state]


def history(db, preference):
    result = []
    previous = ""
    for day, data, checksum in db.execute(
        "SELECT day,payload,checksum FROM nav WHERE preference=? ORDER BY day", (preference,)
    ):
        item = json.loads(data)
        if (
            digest(data) != checksum
            or item["previous"] != previous
            or item["day"] != day
            or item["preference"] != preference
        ):
            raise ValueError("模拟账本校验失败")
        previous = checksum
        result.append(item)
    return result


def transition_model(prices):
    """Two conditional probabilities, each with a symmetric Beta(10,10) prior."""
    moves = [right > left for left, right in pairwise(prices)]
    up = [10, 10]
    total = [20, 20]
    for previous, current in pairwise(moves):
        total[previous] += 1
        up[previous] += current
    return [up[i] / total[i] for i in (0, 1)]


def forward_scores(records):
    """Score only previously recorded estimates, including across application restarts."""
    losses = []
    checked = []
    paired = []
    for before, after in pairwise(records):
        forecast = before.get("forecast")
        if not forecast or forecast["model"] != "nav-direction-v1" or forecast["through"] != before["day"]:
            continue
        target = int(after["equity"] > before["equity"])
        loss = (target - forecast["up"]) ** 2
        losses.append(loss)
        trial = before.get("challenger", {})
        if trial.get("model") == "direction-transition-v1" and trial.get("through") == before["day"]:
            paired.append((loss, (target - trial["up"]) ** 2))
        if before.get("unverified_positions") == after.get("unverified_positions") == [] and any(
            p["positions"] for r in (before, after) for p in r["products"].values()
        ):
            checked.append(loss)
    return {
        "scored": len(losses),
        "paired": len(paired),
        "paired_reference": sum(x for x, _ in paired) / len(paired) if paired else None,
        "paired_challenger": sum(y for _, y in paired) / len(paired) if paired else None,
        "brier": sum(losses) / len(losses) if losses else None,
        "checked_scored": len(checked),
        "checked_brier": sum(checked) / len(checked) if checked else None,
        "baseline_brier": 0.25,
        "deployment_allowed": False,
    }


def summary(records, status):
    base = {"status": status, "execution_enabled": False, "automatic_deployment": False, "sessions": len(records)}
    if not records:
        return base
    latest = records[-1]
    periods = {}
    for label, span in (("近一周", 7), ("近一月", 30), ("近一年", 365)):
        cutoff = (datetime.fromisoformat(latest["day"]) - timedelta(days=span)).date().isoformat()
        prior = next((x for x in reversed(records) if x["day"] <= cutoff), None)
        periods[label] = latest["equity"] / prior["equity"] - 1 if prior else None
    return {**base, **latest, "start": records[0]["day"], "periods": periods, "pnl": latest["equity"] - CAPITAL}


def frozen_holdout(products):
    """Freeze after training and evaluate the final 60 changes without refitting."""
    from .research_models import _features, _predict

    prices = [sum(values) for values in zip(*(p["nav_minor"] for p in products), strict=True)]
    split = len(prices) - 60
    if split < 61 or min(prices) <= 0:
        raise ValueError("历史净值不足或无效")
    weights, _ = fit_direction(prices[:split])
    transition = transition_model(prices[:split])
    trial_loss = sum(
        (int(prices[i] > prices[i - 1]) - transition[prices[i - 1] > prices[i - 2]]) ** 2
        for i in range(split, len(prices))
    )
    predictions = [_predict(weights, _features(prices, i)) for i in range(split - 1, len(prices) - 1)]
    loss = sum((int(prices[i] > prices[i - 1]) - p) ** 2 for i, p in enumerate(predictions, split))
    return {
        "training_points": split,
        "challenger_brier": trial_loss / 60,
        "scored": 60,
        "brier": loss / 60,
        "baseline_brier": 0.25,
        "deployment_allowed": False,
    }


def learn(records):
    """Score the frozen reference and challenger before updating on each observed NAV."""
    from .research_models import _features, _predict

    prices = [r["equity"] for r in records]
    if len(prices) < 11:
        return {"observations": len(prices), "scored": 0, "deployment_allowed": False}
    weights, loss = fit_direction(prices)
    count = len(prices) - 11
    return {
        "observations": len(prices),
        "scored": count,
        "brier": loss / count if count else None,
        "baseline_brier": 0.25,
        "next_up": _predict(weights, _features(prices, len(prices) - 1)),
        "deployment_allowed": False,
    }


def fit_direction(prices):
    from .research_models import _features, _predict

    weights = [0.0] * 5
    loss = 0.0
    for i in range(10, len(prices) - 1):
        x = _features(prices, i)
        probability = _predict(weights, x)
        target = int(prices[i + 1] > prices[i])
        loss += (target - probability) ** 2
        weights = [w + 0.025 * (target - probability) * f for w, f in zip(weights, x, strict=True)]
    return weights, loss


def review(records, approved=False):
    from .local_advisor import review as check

    latest = records[-1]
    now = datetime.now(UTC)
    cutoff = now.isoformat()
    subject = "SIM-CN"
    event = datetime.fromisoformat(latest["day"] + "T15:00:00+08:00").isoformat()
    text = f"模拟组合累计盈亏{(latest['equity'] - CAPITAL) / 100:.2f}元，收盘覆盖{latest['count']}/{latest['total']}，观察{len(records)}期。"
    data = {
        "schema": "evoquant.financial-cognition-input/1",
        "dataset_kind": "authorized_local",
        "request": {
            "market": "CN_A",
            "instrument": subject,
            "horizon_minutes": 1440,
            "as_of": cutoff,
            "matures_at": (now + timedelta(days=1)).isoformat(),
            "phase": "monitor",
            "regime": "unknown",
        },
        "risk": {
            "data_health": "healthy" if now.astimezone(CN).date().isoformat() == latest["day"] else "stale",
            "liquidity": "unknown",
            "risk_budget_ok": False,
            "estimated_cost_bps": 15,
        },
        "evidence": [
            {
                "id": "nav",
                "key": "sim-nav",
                "source": "local-ledger",
                "source_sha256": digest(encoded(records)),
                "event_at": event,
                "published_at": cutoff,
                "available_at": cutoff,
                "subject": subject,
                "predicate": "performance",
                "object": text,
            }
        ],
        "experts": [],
    }
    return check(data, approved=approved)


def operation_summary(db, preference, now):
    first, days, settled, complete = db.execute(
        "SELECT min(day),count(*),sum(settled),sum(verified) FROM observation WHERE preference=?",
        (preference,),
    ).fetchone()
    missing = 0
    if first:
        cursor = datetime.fromisoformat(first).date()
        end = now.date() - timedelta(days=int((now.hour, now.minute) < (15, 15)))
        while cursor <= end:
            missing += cursor.weekday() < 5
            cursor += timedelta(days=1)
    return {
        "first": first,
        "observed": days,
        "settled": settled or 0,
        "verified": complete or 0,
        "missing_weekdays": max(0, missing - days),
    }


def calendar_operations(db, preference, now, clock):
    """Additional denominator; never change historical weekday counts."""
    rows = dict(db.execute("SELECT day,settled FROM observation WHERE preference=?", (preference,)))
    first = min(rows, default=None)
    end = now.date()
    if (now.hour, now.minute) < (15, 15) or (clock and clock.state(now) not in ("after_close", "closed_date")):
        end -= timedelta(days=1)
    result = {
        "calendar_source": clock.source if clock else None,
        "expected_sessions": None,
        "observed_sessions": None,
        "missing_sessions": None,
        "unsettled_sessions": None,
        "closed_date_observations": None,
    }
    if clock is None or now < clock.known_at or not clock.first_day <= now.date() <= clock.last_day:
        return result
    start = datetime.fromisoformat(first).date() if first else now.date()
    if start < clock.first_day:
        return result
    expected = {day.isoformat() for day, intervals in clock.sessions if start <= day <= end and intervals}
    closed = {day.isoformat() for day, intervals in clock.sessions if start <= day <= end and not intervals}
    seen = expected.intersection(rows)
    result.update(
        expected_sessions=len(expected),
        observed_sessions=len(seen),
        missing_sessions=len(expected - seen),
        unsettled_sessions=sum(not rows[d] for d in seen),
        closed_date_observations=len(closed.intersection(rows)),
    )
    return result


def calendar_forward_scores(records, clock, now):
    """Audit the legacy next-recorded NAV forecast subset with exactly one scheduled session elapsed.

    No forecast is relabeled or backfilled; no score licenses deployment.
    """
    losses, paired = [], []
    skipped = {"unknown_or_not_closed": 0, "different_horizon": 0, "unverified_positions": 0}
    for before, after in pairwise(records):
        forecast = before.get("forecast")
        if not forecast or forecast["model"] != "nav-direction-v1" or forecast["through"] != before["day"]:
            continue
        target = None
        if clock is not None:
            # Only a calendar available by the originating close qualifies.
            origin_cutoff = datetime.fromisoformat(before["day"] + "T15:15:00+08:00")
            if clock.known_at <= origin_cutoff:
                try:
                    target = clock.outcome_day(before["day"], 1, as_of=now)
                except ValueError:
                    pass
        if target is None:
            skipped["unknown_or_not_closed"] += 1
            continue
        if after["day"] != target:
            skipped["different_horizon"] += 1
            continue
        if not (
            before.get("unverified_positions") == after.get("unverified_positions") == []
            and any(p["positions"] for r in (before, after) for p in r["products"].values())
        ):
            skipped["unverified_positions"] += 1
            continue
        direction = int(after["equity"] > before["equity"])
        loss = (direction - forecast["up"]) ** 2
        losses.append(loss)
        trial = before.get("challenger", {})
        if trial.get("model") == "direction-transition-v1" and trial.get("through") == before["day"]:
            paired.append((loss, (direction - trial["up"]) ** 2))
    return {
        "horizon": "legacy_next_recorded_nav_subset_exactly_one_scheduled_session",
        "scored": len(losses),
        "paired": len(paired),
        "excluded": skipped,
        "brier": sum(losses) / len(losses) if losses else None,
        "paired_reference": sum(x for x, _ in paired) / len(paired) if paired else None,
        "paired_challenger": sum(y for _, y in paired) / len(paired) if paired else None,
        "deployment_allowed": False,
    }


def run(
    root,
    preference,
    *,
    refresh=True,
    advisor=False,
    fixed_feed=None,
    reference_feed=None,
    session_clock=_LEGACY_CALENDAR,
):
    if preference not in PREFERENCES:
        raise ValueError("请选择风险偏好")
    calendar_mode = session_clock is not _LEGACY_CALENDAR
    if (
        calendar_mode
        and session_clock is not None
        and not (isinstance(session_clock, SessionClock) and session_clock.market == "CN_A")
    ):
        raise ValueError("需要已核验的 CN_A 日历")
    strict = os.getenv("EVO_REQUIRE_DUAL", "0")
    if strict not in ("0", "1"):
        raise ValueError("双源核验设置无效")
    root = Path(root) / "dual-only" if strict == "1" else Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / ("daily-six.sqlite" if fixed_feed is not None else "daily-simulation.sqlite")
    if path.is_symlink():
        raise ValueError("无效账本路径")
    now = datetime.now(CN)
    day = now.date().isoformat()
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS market(day TEXT PRIMARY KEY,payload BLOB,checksum TEXT);
            CREATE TABLE IF NOT EXISTS nav(preference TEXT,day TEXT,payload BLOB,checksum TEXT,PRIMARY KEY(preference,day));
            CREATE TABLE IF NOT EXISTS observation(
                preference TEXT,day TEXT,settled INTEGER,verified INTEGER,status TEXT,
                PRIMARY KEY(preference,day));
            CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY,checked TEXT,details TEXT);
            CREATE TABLE IF NOT EXISTS retry(id INTEGER PRIMARY KEY,until INTEGER);
        """)
        records = history(db, preference)
        status = "等待工作日收盘后更新"
        cal_state = (session_clock.state(now) if session_clock else "unknown") if calendar_mode else None
        if calendar_mode and cal_state == "unknown":
            status = "日历未知，暂停行情和结算"
        elif calendar_mode and cal_state == "closed_date":
            status = "休市，保留原账本"
        elif records and records[-1]["day"] == day:
            status = "今日已对账"
        elif (
            refresh
            and (cal_state == "after_close" if calendar_mode else now.weekday() < 5)
            and (now.hour, now.minute) >= (15, 15)
        ):
            row = db.execute("SELECT payload,checksum FROM market WHERE day=?", (day,)).fetchone()
            snapshot = None
            if row:
                if digest(row[0]) != row[1]:
                    raise ValueError("当日快照校验失败")
                snapshot = json.loads(row[0])
            else:
                db.execute("BEGIN IMMEDIATE")
                retry = db.execute("SELECT until FROM retry WHERE id=1").fetchone()
                if retry and retry[0] > time.time():
                    status = "行情暂不可用，稍后自动重试"
                else:
                    db.execute("INSERT OR REPLACE INTO retry VALUES(1,?)", (int(time.time()) + 3600,))
                    db.commit()
                    priority = {
                        code
                        for product in (records[-1]["products"].values() if records else ())
                        for key in ("positions", "plan")
                        for code in product[key]
                    }
                    snapshot, checks = market_sources.select(
                        now,
                        lambda: scan(now) if fixed_feed is None else fixed_snapshot(now, fixed_feed),
                        fixed=fixed_feed is not None,
                        priority=priority,
                        cached_roster=lambda: recent_roster(db, now),
                        reference=(lambda: portfolio_reference(now, reference_feed, priority))
                        if reference_feed is not None
                        else None,
                    )
                    with db:
                        db.execute("INSERT OR REPLACE INTO checks VALUES(1,?,?)", (now.isoformat(), json.dumps(checks)))
                    if not snapshot:
                        status = "行情校验暂停，保留原账本，一小时后重试"
            if (
                snapshot
                and strict == "1"
                and (not snapshot["rows"] or set(snapshot["rows"]) != set(snapshot.get("verified_codes", [])))
            ):
                status = "行情未全部双源核验，严格账本暂停入账"
                snapshot = None
            if snapshot:
                db.execute("BEGIN IMMEDIATE")
                try:
                    records = advance(db, day, snapshot, preference)
                    status = "今日已对账"
                except HoldingUnavailable:
                    db.rollback()
                    status = "行情缺失或前收盘不一致，保留上次净值并暂停持仓对账"
            settled = bool(records and records[-1]["day"] == day)
            verified = settled and records[-1]["count"] == records[-1]["cross_checked"]
            db.execute(
                "INSERT INTO observation VALUES(?,?,?,?,?) ON CONFLICT(preference,day) DO UPDATE SET "
                "settled=excluded.settled,verified=excluded.verified,status=excluded.status "
                "WHERE observation.settled=0 AND excluded.settled=1",
                (preference, day, settled, verified, status),
            )
        result = summary(records, status)
        result["strict"] = strict == "1"
        result["operations"] = operation_summary(db, preference, now)
        last_check = db.execute("SELECT checked,details FROM checks WHERE id=1").fetchone()
        if last_check:
            result["checked_at"] = last_check[0]
            result["health"] = json.loads(last_check[1])
        result["learning"] = learn(records)
        result["forward"] = forward_scores(records)
        result["scope"] = "fixed-six" if fixed_feed is not None else "mainland"
        if calendar_mode:
            result["calendar_state"] = cal_state
            result["calendar_operations"] = calendar_operations(db, preference, now, session_clock)
            result["calendar_forward"] = calendar_forward_scores(records, session_clock, now)
    if records and advisor:
        result["review"] = review(records, True)
    return result


def daily_accounts(root, preference, feed, *, refresh=True, advisor=False, session_clock=_LEGACY_CALENDAR):
    accounts = {}
    for key, source in (("fixed-six", feed), ("mainland", None)):
        try:
            accounts[key] = run(
                root,
                preference,
                refresh=refresh,
                advisor=advisor and source is None,
                fixed_feed=source,
                reference_feed=feed if source is None else None,
                session_clock=session_clock,
            )
        except (ValueError, sqlite3.Error, OSError, KeyError, TypeError, ArithmeticError):
            accounts[key] = {
                "status": "账本或持仓行情校验异常，已暂停推进",
                "sessions": 0,
                "scope": key,
                "execution_enabled": False,
            }
    return accounts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--preference", choices=PREFERENCES)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--session-calendar", type=Path)
    parser.add_argument("--require-session-calendar", action="store_true")
    args = parser.parse_args()
    preference = args.preference or (args.workspace / "simulation-risk.txt").read_text(encoding="utf-8")
    from .automatic_market import DesktopMarket
    from .studio2_tools import LocalTools

    feed = DesktopMarket(LocalTools(args.workspace))
    clock = _LEGACY_CALENDAR
    if args.session_calendar:
        try:
            clock = SessionClock.from_path(args.session_calendar)
            if clock.market != "CN_A":
                raise ValueError("需要 CN_A 日历")
        except (ValueError, OSError, TypeError) as exc:
            parser.error(str(exc))
    elif args.require_session_calendar:
        clock = None
    result = daily_accounts(
        args.workspace, preference, feed, refresh=not args.status, advisor=args.review, session_clock=clock
    )
    print(json.dumps(result, ensure_ascii=False))
    if not args.status and any(r["status"].startswith(("行情", "账本", "日历未知")) for r in result.values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
