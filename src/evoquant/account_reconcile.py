"""Private, read-only linear USDT account-export reconciliation; never connects to an account."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from decimal import Decimal, localcontext
from pathlib import Path, PurePosixPath

from .report import digest, encoded

INPUT_SCHEMA = "evoquant.vps-account-reconcile-input/1"
REPORT_SCHEMA = "evoquant.vps-account-reconcile/1"
MODEL = "linear_usdt_wallet_plus_unrealized"
STREAMS = {
    "equity",
    "fills",
    "contracts",
    "provenance",
    "cashflows",
    "funding",
    "adjustments",
    "positions",
    "risk_events",
}
MONETARY = {"equity", "fills", "contracts", "cashflows", "funding", "adjustments", "positions"}
MAX_INPUT = 32 * 1024 * 1024
MAX_TOTAL = 96 * 1024 * 1024
MAX_REPORT = 8 * 1024 * 1024
MAX_RECORDS = 100_000
MAX_INSTRUMENTS = 512
HEX = re.compile(r"[0-9a-f]{64}\Z")
DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]{1,8})?\Z")
ZERO = Decimal(0)
MAX_AMOUNT = Decimal(10**15)


def _json(raw):
    def pairs(xs):
        result = {}
        for k, v in xs:
            if k in result:
                raise ValueError("duplicate JSON key")
            result[k] = v
        return result

    def reject(s):
        raise ValueError(f"nonfinite JSON value: {s}")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)


def _read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("expected bounded local regular file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("input exceeds read bound")
    return raw


def _path(root, value):
    if type(value) is not str or not value or "\\" in value or ":" in value:
        raise ValueError("expected local relative POSIX input path")
    rel = PurePosixPath(value)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise ValueError("input path must remain in manifest directory")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("symlink input refused")
    if not path.resolve().is_relative_to(root):
        raise ValueError("input path escapes manifest directory")
    return path


def _text(x, name, limit=128):
    if type(x) is not str or not x.strip() or len(x) > limit or any(ord(c) < 32 for c in x):
        raise ValueError(f"{name}: expected bounded nonempty declaration")
    return x


def _amount(x, name, *, positive=False, optional=False):
    if optional and x is None:
        return None
    if type(x) is not str or len(x) > 40 or not DECIMAL.fullmatch(x):
        raise ValueError(f"{name}: explicit signed decimal string, up to 8 fractional places required")
    value = Decimal(x)
    if abs(value) > MAX_AMOUNT or (positive and value <= 0):
        raise ValueError(f"{name}: amount outside declared bound")
    return value


def _stamp(x, name):
    if type(x) is str and x.isascii() and x.isdigit() and len(x) <= 15:
        x = int(x)
    if type(x) is not int or not 0 < x <= 253402300799999:
        raise ValueError(f"{name}: exact positive UTC milliseconds required")
    return x


def _fmt(x):
    if x is None:
        return None
    if x == 0:
        return "0"
    fixed = format(x, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _fields(obj, required, optional=()):
    if type(obj) is not dict or not set(required) <= set(obj) <= set(required) | set(optional):
        raise ValueError("invalid normalized record fields")


def _list(obj, name, limit=MAX_RECORDS):
    if type(obj) is not list or len(obj) > limit:
        raise ValueError(f"{name}: expected bounded array")
    return obj


def _currency(value):
    if value != "USDT":
        raise ValueError("only explicit single USDT currency is supported; no FX")


def _manifest(path):
    raw = _read(path, 65536)
    m = _json(raw)
    _fields(
        m,
        (
            "schema",
            "account_scope",
            "source_kind",
            "currency",
            "amount_unit",
            "timestamp_unit",
            "valuation_model",
            "start_ms",
            "end_ms",
            "inputs",
        ),
    )
    if m["schema"] != INPUT_SCHEMA or m["valuation_model"] != MODEL:
        raise ValueError("unsupported account reconciliation contract")
    _currency(m["currency"])
    if m["amount_unit"] != "USDT_decimal" or m["timestamp_unit"] != "UTC_ms":
        raise ValueError("declare exact USDT decimal amounts and UTC milliseconds")
    _text(m["account_scope"], "account_scope", 200)
    if m["source_kind"] not in {"synthetic", "user_declared"}:
        raise ValueError("source kind must be synthetic or user_declared")
    if type(m["start_ms"]) is not int or type(m["end_ms"]) is not int:
        raise ValueError("manifest window must use integer UTC milliseconds")
    start, end = _stamp(m["start_ms"], "start_ms"), _stamp(m["end_ms"], "end_ms")
    if start >= end:
        raise ValueError("invalid reconciliation interval")
    entries = m["inputs"]
    if type(entries) is not dict or "equity" not in entries or set(entries) - STREAMS:
        raise ValueError("equity stream required; other streams are explicit optional local inputs")
    root, data, evidence = path.parent.resolve(), {}, {}
    total = 0
    used = set()
    for name in sorted(entries):
        spec = entries[name]
        _fields(spec, ("path", "sha256", "source", "coverage"))
        _text(spec["source"], "source", 200)
        if type(spec["sha256"]) is not str or not HEX.fullmatch(spec["sha256"]):
            raise ValueError("expected explicit lowercase file SHA-256")
        coverage = spec["coverage"]
        _fields(coverage, ("start_ms", "end_ms", "completeness"))
        if type(coverage["start_ms"]) is not int or type(coverage["end_ms"]) is not int:
            raise ValueError("coverage uses integer UTC milliseconds")
        lo, hi = coverage["start_ms"], coverage["end_ms"]
        completeness = coverage["completeness"]
        if not start <= lo < hi <= end or completeness not in {"complete", "partial", "unknown"}:
            raise ValueError("invalid stream coverage")
        if (completeness == "complete" or name in {"equity", "positions"}) and (lo, hi) != (start, end):
            raise ValueError("complete streams and boundary snapshot streams must match the audit window")
        file = _path(root, spec["path"])
        if file in used:
            raise ValueError("one file cannot be reused as different evidence streams")
        used.add(file)
        remaining = MAX_TOTAL - total
        if remaining <= 0:
            raise ValueError("aggregate input byte bound exceeded")
        blob = _read(file, min(MAX_INPUT, remaining))
        total += len(blob)
        if digest(blob) != spec["sha256"]:
            raise ValueError(f"{name}: input file SHA-256 mismatch")
        data[name] = _json(blob)
        if data[name] is None:
            raise ValueError(f"{name}: null is not evidence; omit missing stream or declare a valid empty export")
        evidence[name] = {
            "present": True,
            "sha256": digest(blob),
            "source": spec["source"],
            "coverage": coverage,
            "source_authenticated": False,
        }
    for name in sorted(STREAMS - set(entries)):
        evidence[name] = {
            "present": False,
            "sha256": None,
            "source": None,
            "coverage": None,
            "source_authenticated": False,
        }
    return raw, m, start, end, data, evidence


def _window_stamp(value, name, evidence, start, end):
    ts = _stamp(value, name)
    cov = evidence[name]["coverage"]
    if not start < ts <= end or not cov["start_ms"] < ts <= cov["end_ms"]:
        raise ValueError(f"{name}: event outside declared (start,end] coverage")
    return ts


def _snapshots(raw, start, end):
    items = _list(raw, "equity", 2)
    if len(items) != 2:
        raise ValueError("exact opening and closing equity snapshots required")
    result = []
    for row, ts in zip(items, (start, end), strict=True):
        _fields(row, ("ts_ms", "currency", "equity", "wallet_balance", "unrealized_pnl"))
        _currency(row["currency"])
        if _stamp(row["ts_ms"], "equity timestamp") != ts:
            raise ValueError("equity snapshots must match the audit boundaries exactly")
        result.append(
            {
                "ts_ms": ts,
                "equity": _amount(row["equity"], "equity"),
                "wallet_balance": _amount(row["wallet_balance"], "wallet_balance", optional=True),
                "unrealized_pnl": _amount(row["unrealized_pnl"], "unrealized_pnl", optional=True),
            }
        )
    return result


def _contracts(raw):
    if raw is None:
        return {}
    if type(raw) is not dict or len(raw) > MAX_INSTRUMENTS:
        raise ValueError("bounded contract specification map required")
    out = {}
    for symbol, spec in raw.items():
        _text(symbol, "instrument")
        _fields(spec, ("type", "settle_ccy", "ctval_unit", "ctVal"))
        if spec["type"] != "linear" or spec["ctval_unit"] != "base" or spec["settle_ccy"] != "USDT":
            raise ValueError("explicit linear USDT contract with base units per contract required")
        out[symbol] = _amount(spec["ctVal"], "contract face", positive=True)
    return out


def _provenance(raw):
    if raw is None:
        return {}
    if type(raw) is not dict or len(raw) > MAX_RECORDS:
        raise ValueError("bounded order provenance map required")
    for order, spec in raw.items():
        _text(order, "order id")
        _fields(spec, ("module", "source"))
        _text(spec["module"], "module")
        _text(spec["source"], "provenance source", 200)
    return raw


def _fills(raw, contracts, provenance, evidence, start, end):
    if raw is None:
        return None, set()
    seen, missing = set(), set()
    by_inst, by_module = defaultdict(list), defaultdict(list)
    rows = []
    timestamps = []
    for row in _list(raw, "fills"):
        _fields(row, ("instId", "tradeId", "ts", "fillPx", "fillSz", "fillPnl", "fee", "feeCcy", "pnlCcy"), ("ordId",))
        symbol, trade = _text(row["instId"], "instrument"), _text(row["tradeId"], "trade id")
        ident = (symbol, trade)
        if ident in seen:
            raise ValueError("duplicate fill identifier")
        seen.add(ident)
        timestamps.append(_window_stamp(row["ts"], "fills", evidence, start, end))
        _currency(row["feeCcy"])
        _currency(row["pnlCcy"])
        px = _amount(row["fillPx"], "fill price", positive=True)
        qty = _amount(row["fillSz"], "fill contracts", positive=True)
        gross = _amount(row["fillPnl"], "exchange-declared realized fill gross PnL")
        fee = _amount(row["fee"], "exchange-declared signed fee")
        order = row.get("ordId")
        if order not in (None, ""):
            _text(order, "order id")
        module = provenance.get(order, {}).get("module", "unknown")
        face = contracts.get(symbol)
        if face is None:
            missing.add(symbol)
        record = (gross, fee, px * qty * face if face is not None else None)
        rows.append(record)
        by_inst[symbol].append(record)
        by_module[module].append(record)

    def totals(items):
        gross = sum((x[0] for x in items), ZERO)
        fee = sum((x[1] for x in items), ZERO)
        notion = None if any(x[2] is None for x in items) else sum((x[2] for x in items), ZERO)
        return {
            "count": len(items),
            "gross_realized_pnl": _fmt(gross),
            "signed_trading_fees": _fmt(fee),
            "net_realized_after_trading_fees": _fmt(gross + fee),
            "all_fill_notional": _fmt(notion),
        }

    return {
        "total": totals(rows),
        "first_event_ms": min(timestamps) if timestamps else None,
        "last_event_ms": max(timestamps) if timestamps else None,
        "by_instrument": {k: totals(v) for k, v in sorted(by_inst.items())},
        "by_declared_module": {k: totals(v) for k, v in sorted(by_module.items())},
        "unknown_module_count": len(by_module.get("unknown", [])),
        "missing_contract_specifications": sorted(missing),
        "provenance_authenticated": False,
    }, missing


def _money_events(name, raw, evidence, start, end, event_ids):
    if raw is None:
        return None
    by_kind = defaultdict(list)
    by_inst = defaultdict(list)
    amounts = []
    timestamps = []
    for row in _list(raw, name):
        required = ("event_id", "ts_ms", "currency", "kind", "amount")
        extra = ("instrument",) if name == "funding" else ("reason",) if name == "adjustments" else ()
        _fields(row, (*required, *extra))
        ident = _text(row["event_id"], "monetary event id")
        if ident in event_ids:
            raise ValueError("duplicate monetary event id across event streams")
        event_ids.add(ident)
        timestamps.append(_window_stamp(row["ts_ms"], name, evidence, start, end))
        _currency(row["currency"])
        amount = _amount(row["amount"], name)
        kind = row["kind"]
        if name == "cashflows":
            if not ((kind == "external_in" and amount > 0) or (kind == "external_out" and amount < 0)):
                raise ValueError("external_in must be positive; external_out negative")
        elif name == "funding":
            if kind != "funding":
                raise ValueError("funding stream requires funding event kind")
            instrument = _text(row["instrument"], "funding instrument")
            by_inst[instrument].append(amount)
        else:
            if kind != "other_equity_adjustment":
                raise ValueError("adjustments stream requires explicitly named other equity adjustment")
            _text(row["reason"], "adjustment reason", 300)
        amounts.append(amount)
        by_kind[kind].append(amount)
    return {
        "count": len(amounts),
        "signed_total": _fmt(sum(amounts, ZERO)),
        "first_event_ms": min(timestamps) if timestamps else None,
        "last_event_ms": max(timestamps) if timestamps else None,
        "by_kind": {k: {"count": len(v), "signed_total": _fmt(sum(v, ZERO))} for k, v in sorted(by_kind.items())},
        "by_instrument": {k: {"count": len(v), "signed_total": _fmt(sum(v, ZERO))} for k, v in sorted(by_inst.items())},
    }


def _positions(raw, contracts, start, end):
    if raw is None:
        return None, set()
    items = _list(raw, "positions snapshots", 2)
    if len(items) != 2:
        raise ValueError("opening and closing positions snapshots required")
    result, missing = [], set()
    for snapshot, ts in zip(items, (start, end), strict=True):
        _fields(snapshot, ("ts_ms", "currency", "positions"))
        _currency(snapshot["currency"])
        if _stamp(snapshot["ts_ms"], "position snapshot timestamp") != ts:
            raise ValueError("position snapshots must match boundaries exactly")
        seen, records = set(), []
        for row in _list(snapshot["positions"], "positions", 2 * MAX_INSTRUMENTS):
            _fields(row, ("instrument", "side", "contracts", "entry_price", "mark_price", "unrealized_pnl"))
            instrument = _text(row["instrument"], "position instrument")
            side = row["side"]
            if side not in ("long", "short") or (instrument, side) in seen:
                raise ValueError("duplicate or invalid instrument/side position")
            seen.add((instrument, side))
            qty = _amount(row["contracts"], "position contracts", positive=True)
            entry = _amount(row["entry_price"], "entry price", positive=True)
            mark = _amount(row["mark_price"], "mark price", positive=True)
            upnl = _amount(row["unrealized_pnl"], "declared position unrealized PnL")
            face = contracts.get(instrument)
            if face is None:
                missing.add(instrument)
                calc = None
            else:
                calc = qty * face * (mark - entry) * (1 if side == "long" else -1)
            records.append(
                {
                    "instrument": instrument,
                    "side": side,
                    "contracts": _fmt(qty),
                    "declared_unrealized_pnl": _fmt(upnl),
                    "calculated_linear_unrealized_pnl": _fmt(calc),
                    "declared_minus_calculated": _fmt(upnl - calc if calc is not None else None),
                }
            )
        records.sort(key=lambda r: (r["instrument"], r["side"]))
        total = sum((Decimal(r["declared_unrealized_pnl"]) for r in records), ZERO)
        calculated = (
            None
            if any(r["calculated_linear_unrealized_pnl"] is None for r in records)
            else sum((Decimal(r["calculated_linear_unrealized_pnl"]) for r in records), ZERO)
        )
        result.append(
            {
                "ts_ms": ts,
                "open_positions": len(records),
                "declared_position_upnl_total": _fmt(total),
                "calculated_position_upnl_total": _fmt(calculated),
                "per_position_mismatch_count": sum(r["declared_minus_calculated"] not in (None, "0") for r in records),
                "positions": records,
            }
        )
    return result, missing


def _risk_events(raw, evidence, start, end):
    if raw is None:
        return None
    seen, counts = set(), defaultdict(int)
    timestamps = []
    for row in _list(raw, "risk_events"):
        _fields(row, ("event_id", "ts_ms", "kind", "reason"), ("instrument",))
        event = _text(row["event_id"], "risk event id")
        if event in seen:
            raise ValueError("duplicate risk event")
        seen.add(event)
        timestamps.append(_window_stamp(row["ts_ms"], "risk_events", evidence, start, end))
        if row["kind"] not in {"stop", "liquidation", "margin_alert", "manual_pause", "other"}:
            raise ValueError("unsupported risk event kind")
        _text(row["reason"], "risk reason", 300)
        if row.get("instrument") is not None:
            _text(row["instrument"], "risk instrument")
        counts[row["kind"]] += 1
    return {
        "count": len(seen),
        "by_kind": dict(sorted(counts.items())),
        "monetary_effect_counted": False,
        "first_event_ms": min(timestamps) if timestamps else None,
        "last_event_ms": max(timestamps) if timestamps else None,
    }


def _decimal_or_none(x):
    return None if x is None else Decimal(x)


def _difference(left, right):
    return None if left is None or right is None else left - right


def _complete(evidence, name):
    return evidence[name]["present"] and evidence[name]["coverage"]["completeness"] == "complete"


def audit(manifest_path):
    with localcontext() as ctx:
        # Exact products of bounded 24-scale position/notional terms and sums of 100k rows.
        ctx.prec = 100
        return _audit(Path(manifest_path))


def _audit(path):
    raw, m, start, end, data, evidence = _manifest(path)
    opening, closing = _snapshots(data["equity"], start, end)
    contracts, provenance = _contracts(data.get("contracts")), _provenance(data.get("provenance"))
    fills, missing_fill_specs = _fills(data.get("fills"), contracts, provenance, evidence, start, end)
    event_ids = set()
    cash = _money_events("cashflows", data.get("cashflows"), evidence, start, end, event_ids)
    funding = _money_events("funding", data.get("funding"), evidence, start, end, event_ids)
    adjustments = _money_events("adjustments", data.get("adjustments"), evidence, start, end, event_ids)
    positions, missing_pos_specs = _positions(data.get("positions"), contracts, start, end)
    risks = _risk_events(data.get("risk_events"), evidence, start, end)

    def monetary_total(stream):
        return None if stream is None else Decimal(stream["signed_total"])

    components = {
        "external_scope_cashflows": monetary_total(cash),
        "gross_realized_fill_pnl": None if fills is None else Decimal(fills["total"]["gross_realized_pnl"]),
        "signed_trading_fees": None if fills is None else Decimal(fills["total"]["signed_trading_fees"]),
        "signed_funding": monetary_total(funding),
        "explicit_other_equity_adjustments": monetary_total(adjustments),
    }
    upnl_change = _difference(closing["unrealized_pnl"], opening["unrealized_pnl"])
    wallet_change = _difference(closing["wallet_balance"], opening["wallet_balance"])
    equity_change = closing["equity"] - opening["equity"]
    known_wallet = sum((v for v in components.values() if v is not None), ZERO)
    components["unrealized_pnl_change"] = upnl_change
    known_equity = sum((v for v in components.values() if v is not None), ZERO)
    differences = {
        "equity_delta_minus_known_components": equity_change - known_equity,
        "wallet_delta_minus_known_components": _difference(wallet_change, known_wallet),
    }
    for i, snap in enumerate((opening, closing)):
        boundary = "opening" if i == 0 else "closing"
        if snap["wallet_balance"] is None or snap["unrealized_pnl"] is None:
            differences[f"{boundary}_equity_minus_wallet_and_upnl"] = None
        else:
            differences[f"{boundary}_equity_minus_wallet_and_upnl"] = (
                snap["equity"] - snap["wallet_balance"] - snap["unrealized_pnl"]
            )
        positions_upnl = None if positions is None else Decimal(positions[i]["declared_position_upnl_total"])
        positions_calculated = (
            None if positions is None else _decimal_or_none(positions[i]["calculated_position_upnl_total"])
        )
        differences[f"{boundary}_snapshot_upnl_minus_declared_positions"] = _difference(
            snap["unrealized_pnl"], positions_upnl
        )
        differences[f"{boundary}_snapshot_upnl_minus_calculated_positions"] = _difference(
            snap["unrealized_pnl"], positions_calculated
        )
    missing = sorted(name for name in MONETARY if not _complete(evidence, name))
    missing_fields = sorted(
        f"{name}.{key}"
        for name, snap in (("opening", opening), ("closing", closing))
        for key in ("wallet_balance", "unrealized_pnl")
        if snap[key] is None
    )
    missing_funding_specs = set() if funding is None else set(funding["by_instrument"]) - set(contracts)
    missing_specs = sorted(missing_fill_specs | missing_pos_specs | missing_funding_specs)
    fully_declared = not missing and not missing_fields and not missing_specs
    nonzero = [k for k, v in differences.items() if v is not None and v != 0]
    position_mismatch = 0 if positions is None else sum(p["per_position_mismatch_count"] for p in positions)
    status = (
        "insufficient_evidence"
        if not fully_declared
        else ("unexplained_difference" if nonzero or position_mismatch else "locally_reconciled")
    )
    attribution_complete = (
        fills is not None
        and _complete(evidence, "fills")
        and _complete(evidence, "provenance")
        and fills["unknown_module_count"] == 0
    )
    report = {
        "schema": REPORT_SCHEMA,
        "manifest_sha256": digest(raw),
        "account_scope": m["account_scope"],
        "source_kind": m["source_kind"],
        "currency": "USDT",
        "amount_unit": "USDT_decimal",
        "timestamp_unit": "UTC_ms",
        "valuation_model": MODEL,
        "interval": {"start_ms": start, "end_ms": end, "event_boundary": "(start,end]"},
        "status": status,
        "all_monetary_evidence_declared_complete": fully_declared,
        "missing_or_incomplete_monetary_streams": missing,
        "missing_snapshot_fields": missing_fields,
        "missing_contract_specifications": missing_specs,
        "evidence": evidence,
        "snapshots": [{k: _fmt(v) if isinstance(v, Decimal) else v for k, v in s.items()} for s in (opening, closing)],
        "equity_change": _fmt(equity_change),
        "wallet_change": _fmt(wallet_change),
        "known_components": {k: _fmt(v) for k, v in components.items()},
        "unknown_components": [k for k, v in components.items() if v is None],
        "known_components_total": _fmt(known_equity),
        "known_wallet_components_total": _fmt(known_wallet),
        "differences": {k: _fmt(v) for k, v in differences.items()},
        "nonzero_difference_fields": nonzero,
        "individual_position_mismatch_count": position_mismatch,
        "cashflow_adjusted_equity_change_not_return": _fmt(
            equity_change - components["external_scope_cashflows"] if _complete(evidence, "cashflows") else None
        ),
        "fill_attribution": fills,
        "external_cashflows": cash,
        "funding": funding,
        "explicit_adjustments": adjustments,
        "positions": positions,
        "risk_events": risks,
        "risk_event_coverage_declared_complete": _complete(evidence, "risk_events"),
        "module_attribution_complete_declared": attribution_complete,
        "full_review_evidence_declared_complete": (
            fully_declared and _complete(evidence, "risk_events") and attribution_complete
        ),
        "external_completeness_authenticated": False,
        "account_reconstruction_certified": False,
        "investment_return_certified": False,
        "no_account_access": True,
        "model_calls": 0,
        "automatic_deployment": False,
        "limitations": [
            "scope and completeness are caller declarations, not exchange authentication or proof of historical truth",
            "single-USDT linear wallet plus unrealized model only; no multi-currency collateral, borrowing, options, or FX",
            "fills use declared realized gross PnL and signed fees, not a reconstruction of actual position history",
            "event streams must not overlap economically; duplicate event IDs are rejected but different IDs cannot prove no double counting",
            "exact decimal differences against known components only; missing/partial streams never establish complete reconciliation",
            "position marks and entry prices are declared; exact linear unrealized calculation does not certify exchange rounding or marks",
            "risk events have no monetary effect here; liquidation charges must be separate non-overlapping monetary evidence",
            "cashflow-adjusted equity change is a currency amount, not TWR, IRR, performance evidence, or investment advice",
        ],
    }
    report["report_sha256"] = digest(encoded(report))
    return report


def run(manifest, report, *, verify=False):
    result = audit(manifest)
    raw = encoded(result)
    if len(raw) > MAX_REPORT:
        raise ValueError("account reconciliation report exceeds bound")
    target = Path(report)
    if verify:
        if _read(target, MAX_REPORT) != raw:
            raise ValueError("account reconciliation report or inputs changed")
        return {"verified": True, "status": result["status"], "report_sha256": result["report_sha256"]}
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    return {"status": result["status"], "report": str(target), "report_sha256": result["report_sha256"]}


def demo(folder):
    """Create one fully artificial local export fixture, never exchange data."""
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    start, end = 1704067200000, 1704153600000
    a, b = "ART-A-USDT-SWAP", "ART-B-USDT-SWAP"
    snapshots = [
        {"ts_ms": start, "currency": "USDT", "equity": "1000", "wallet_balance": "990", "unrealized_pnl": "10"},
        {"ts_ms": end, "currency": "USDT", "equity": "1111", "wallet_balance": "1096", "unrealized_pnl": "15"},
    ]
    positions = [
        {
            "ts_ms": start,
            "currency": "USDT",
            "positions": [
                {
                    "instrument": a,
                    "side": "long",
                    "contracts": "10",
                    "entry_price": "100",
                    "mark_price": "110",
                    "unrealized_pnl": "10",
                }
            ],
        },
        {
            "ts_ms": end,
            "currency": "USDT",
            "positions": [
                {
                    "instrument": b,
                    "side": "short",
                    "contracts": "5",
                    "entry_price": "100",
                    "mark_price": "70",
                    "unrealized_pnl": "15",
                }
            ],
        },
    ]
    fills = [
        {
            "instId": a,
            "tradeId": "art-1",
            "ordId": "order-a",
            "ts": start + 1000,
            "fillPx": "130",
            "fillSz": "10",
            "fillPnl": "30",
            "fee": "-1.25",
            "feeCcy": "USDT",
            "pnlCcy": "USDT",
        },
        {
            "instId": b,
            "tradeId": "art-2",
            "ts": start + 2000,
            "fillPx": "100",
            "fillSz": "5",
            "fillPnl": "0",
            "fee": "-0.75",
            "feeCcy": "USDT",
            "pnlCcy": "USDT",
        },
    ]

    def event(event_id, ts, kind, amount, **extra):
        return {"event_id": event_id, "ts_ms": ts, "currency": "USDT", "kind": kind, "amount": amount, **extra}

    records = {
        "equity": snapshots,
        "positions": positions,
        "fills": fills,
        "contracts": {
            x: {"type": "linear", "settle_ccy": "USDT", "ctval_unit": "base", "ctVal": "0.1"} for x in (a, b)
        },
        "provenance": {"order-a": {"module": "synthetic-trend", "source": "artificial order map"}},
        "cashflows": [
            event("flow-1", start + 3000, "external_in", "100"),
            event("flow-2", end, "external_out", "-20"),
        ],
        "funding": [event("fund-1", start + 4000, "funding", "-3", instrument=b)],
        "adjustments": [
            event("adj-1", start + 5000, "other_equity_adjustment", "1", reason="artificial unrelated adjustment")
        ],
        "risk_events": [
            {
                "event_id": "risk-1",
                "ts_ms": start + 6000,
                "kind": "manual_pause",
                "reason": "synthetic pause; no monetary effect",
                "instrument": b,
            }
        ],
    }
    inputs = {}
    for name, value in records.items():
        raw = encoded(value)
        filename = f"{name}.json"
        with (root / filename).open("xb") as stream:
            stream.write(raw)
        inputs[name] = {
            "path": filename,
            "sha256": digest(raw),
            "source": "artificial fixture",
            "coverage": {"start_ms": start, "end_ms": end, "completeness": "complete"},
        }
    plan = {
        "schema": INPUT_SCHEMA,
        "account_scope": "synthetic single linear USDT account",
        "source_kind": "synthetic",
        "currency": "USDT",
        "amount_unit": "USDT_decimal",
        "timestamp_unit": "UTC_ms",
        "valuation_model": MODEL,
        "start_ms": start,
        "end_ms": end,
        "inputs": inputs,
    }
    manifest = root / "manifest.json"
    manifest.write_bytes(encoded(plan))
    return {"manifest": str(manifest), "synthetic": True}


def main():
    parser = argparse.ArgumentParser(description="Private offline VPS account export reconciliation")
    parser.add_argument("--demo-out", type=Path, help="create artificial fixture only")
    parser.add_argument("--manifest", type=Path)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--out", type=Path)
    output.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        if args.demo_out is not None:
            if args.manifest is not None or args.out is not None or args.verify is not None:
                raise ValueError("demo cannot be mixed with actual input/report")
            result = demo(args.demo_out)
        else:
            if args.manifest is None or (args.out is None and args.verify is None):
                raise ValueError("provide --manifest and --out or --verify")
            result = run(args.manifest, args.verify or args.out, verify=args.verify is not None)
        print(json.dumps(result, sort_keys=True, ensure_ascii=True))
        return 0
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RecursionError) as exc:
        parser.exit(2, f"invalid local reconciliation input/output: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
