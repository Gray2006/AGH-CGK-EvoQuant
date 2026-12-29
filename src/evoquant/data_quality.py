"""Read-only, bounded audit of content-addressed histories for generic portfolios."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
from decimal import Decimal
from itertools import pairwise
from pathlib import Path, PurePosixPath

from .engine import Config
from .history import _build
from .market import FIELDS, MarketProfile, MarketProfileV2, _day, _utc, parse_market
from .portfolio import MAX_ASSETS, MAX_SESSIONS, _identifier
from .portfolio_integrity import proportional_price_path
from .report import digest, encoded

INPUT_SCHEMA = "evoquant.multiasset-data-audit-input/1"
REPORT_SCHEMA = "evoquant.multiasset-data-audit/1"
LIMIT = 32 * 1024 * 1024
TOTAL_LIMIT = 128 * 1024 * 1024
REPORT_LIMIT = 2 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
D = Decimal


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

    obj = json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)
    if type(obj) is not dict:
        raise ValueError("expected JSON object")
    return obj


def _read(path, limit, expected=None):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("expected bounded regular file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("file exceeds read bound")
    if expected is not None and digest(raw) != expected:
        raise ValueError("input SHA-256 mismatch")
    return raw


def _path(root, value, *, directory=False):
    if type(value) is not str or not value or "\\" in value or ":" in value:
        raise ValueError("use local relative POSIX paths")
    rel = PurePosixPath(value)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise ValueError("path must remain in manifest directory")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("symlink inputs refused")
    if not path.resolve().is_relative_to(root):
        raise ValueError("input escapes manifest directory")
    if directory and not path.is_dir():
        raise ValueError("history folder must exist")
    return path


def _issue(code, message, *, details=None):
    row = {"code": code, "message": message}
    if details is not None:
        row["details"] = details
    return row


def _manifest(path):
    raw = _read(path, 65536)
    m = _json(raw)
    if set(m) != {"schema", "currency", "first_session", "last_session", "as_of", "config", "assets"} or (
        m["schema"] != INPUT_SCHEMA
    ):
        raise ValueError("invalid multiasset data audit manifest")
    if type(m["currency"]) is not str or not re.fullmatch(r"[A-Z]{3,8}", m["currency"]):
        raise ValueError("declare one generic portfolio quote currency")
    first, last = _day(m["first_session"]), _day(m["last_session"])
    cutoff = _utc(m["as_of"])
    if first >= last or last > cutoff.date():
        raise ValueError("invalid declared coverage range/as_of")
    if type(m["config"]) is not dict or set(m["config"]) != set(Config.__dataclass_fields__):
        raise ValueError("declare all generic portfolio risk and cost fields")
    config = Config(**m["config"]).values()
    if type(m["assets"]) is not list or not 2 <= len(m["assets"]) <= MAX_ASSETS:
        raise ValueError("audit requires 2..8 assets")
    symbols = set()
    for entry in m["assets"]:
        if type(entry) is not dict or set(entry) != {
            "symbol",
            "folder",
            "history_manifest_sha256",
            "profile_file_sha256",
            "calendar",
            "calendar_sha256",
        }:
            raise ValueError("invalid declared asset fields")
        symbol = _identifier(entry["symbol"])
        if symbol in symbols:
            raise ValueError("duplicate declared asset symbol")
        symbols.add(symbol)
        if any(
            type(entry[k]) is not str or not HEX.fullmatch(entry[k])
            for k in ("history_manifest_sha256", "profile_file_sha256", "calendar_sha256")
        ):
            raise ValueError("expected explicit lowercase SHA-256 digest")
    return raw, m, config, first, last, cutoff


def _profile(raw):
    p = _json(raw)
    cls = MarketProfileV2 if p.get("schema") == "evoquant.market-profile/2" else MarketProfile
    if set(p) != set(cls.__dataclass_fields__):
        raise ValueError("expected complete market profile fields")
    profile = cls(**p)
    profile.values()
    return profile


def _calendar(raw, profile, observed):
    """Reuse the history.verify_calendar contract, comparing the SAME captured bytes."""
    source = io.StringIO(raw.decode("utf-8-sig"), newline="")
    reader = csv.reader(source, strict=True)
    if tuple(next(reader, [])) != FIELDS[:6]:
        raise ValueError("expected market,instrument,currency,date,open_at,close_at calendar")
    declared = {}
    previous = None
    for row in reader:
        if len(row) != 6 or len(declared) >= MAX_SESSIONS:
            raise ValueError("invalid/oversized calendar row")
        if tuple(row[:3]) != (profile.market, profile.instrument, profile.currency):
            raise ValueError("calendar market, instrument or currency mismatch")
        day, start, end = _day(row[3]), _utc(row[4]), _utc(row[5])
        if row[3] in declared:
            raise ValueError(f"duplicate calendar session {row[3]}")
        if (previous is not None and day <= previous) or start >= end:
            raise ValueError("unordered or invalid calendar session")
        previous = day
        declared[row[3]] = tuple(row[4:])
    missing = sorted(set(declared) - set(observed))
    unexpected = sorted(set(observed) - set(declared))
    timing = sorted(d for d in set(declared) & set(observed) if declared[d] != observed[d])
    issues = []
    for code, values, msg in (
        ("calendar_missing_history", missing, "declared sessions missing from history"),
        ("history_outside_calendar", unexpected, "history includes sessions absent from calendar"),
        ("calendar_time_mismatch", timing, "open/close UTC timestamps differ from declared calendar"),
    ):
        if values:
            issues.append(_issue(code, msg, details={"count": len(values), "first_20_dates": values[:20]}))
    if not declared:
        issues.append(_issue("empty_calendar", "calendar has no declared sessions"))
    return declared, issues


def _compatibility(profile, data, raw_market, config):
    """Exact declared agreement with current generic portfolio, not exchange certification."""
    p = profile.values()
    e = data.execution
    blockers = []
    checks = [
        (profile.market != "CN_A", "a_share_rules_unsupported", "generic portfolio does not implement A-share T+1"),
        (p["quantity_step"] == 1, "integer_quantity_step", "generic portfolio requires quantity step one"),
        (p["price_tick"] == D(".01"), "cent_price_tick", "generic portfolio simulates exact cent price ticks"),
        (p["min_order_value"] == D(".01"), "minimum_order_value", "generic portfolio minimum is one unit at one cent"),
        (profile.cash_release_sessions == 0, "immediate_settlement", "generic portfolio has immediate cash settlement"),
        (
            profile.annual_sessions == 252,
            "annual_session_assumption",
            "generic portfolio reports a 252-session annualization assumption",
        ),
        (p["fixed_fee"] == config["fee_fixed"], "fixed_fee_mismatch", "declared fixed fee differs from generic config"),
        (
            p["buy_fee_bps"] == p["sell_fee_bps"] == config["fee_bps"],
            "side_fee_mismatch",
            "generic fees are symmetric and must match config",
        ),
        (
            e.min_buy_units == e.min_sell_units == 1 and e.max_order_units is None,
            "quantity_limit_mismatch",
            "generic portfolio requires unit minimums and no additional maximum-order limit",
        ),
    ]
    for good, code, message in checks:
        if not good:
            blockers.append(_issue(code, message))
    bad_sessions = []
    price_sessions = []
    volume_sessions = []
    reader = csv.DictReader(io.StringIO(raw_market.decode("utf-8"), newline=""), strict=True)
    for bar, limits, original in zip(data.snapshot.bars, e.sessions, reader, strict=True):
        day = str(bar.day)
        if (
            limits.buy_allowed != bar.tradable
            or limits.sell_allowed != bar.tradable
            or limits.lower_price is not None
            or limits.upper_price is not None
        ):
            bad_sessions.append(day)
        if any(price < D(".01") or price * 100 != (price * 100).to_integral_value() for price in (bar.open, bar.close)):
            price_sessions.append(day)
        volume = D(original["volume"])
        if volume != volume.to_integral_value() or volume > 10**12 or (bar.tradable and bar.volume <= 0):
            volume_sessions.append(day)
    for code, days, msg in (
        (
            "session_specific_rules",
            bad_sessions,
            "generic portfolio cannot encode opening bands or asymmetric side restrictions",
        ),
        ("noncent_quotes", price_sessions, "generic portfolio requires positive exact-cent open/close quotes"),
        ("noninteger_or_invalid_volume", volume_sessions, "generic volume must be exact integer count within bounds"),
    ):
        if days:
            blockers.append(_issue(code, msg, details={"count": len(days), "first_20_dates": days[:20]}))
    return blockers


def _audit_one(entry, root, config, first, last, cutoff, currency, fetch):
    out = {
        "symbol": entry["symbol"],
        "history_integrity_verified": False,
        "calendar_matches": False,
        "coverage_matches": False,
        "declared_availability_verified": False,
        "source_authenticity_verified": False,
        "actual_vintage_verified": False,
        "actual_opening_availability_verified": False,
        "generic_compatibility": {"compatible": False, "blockers": []},
        "issues": [],
    }
    try:
        folder = _path(root, entry["folder"], directory=True)

        raw_manifest = fetch(_path(folder, "manifest.json"), 65536, entry["history_manifest_sha256"])
        h = _json(raw_manifest)
        if h.get("schema") != "evoquant.history/1":
            raise ValueError("unsupported history manifest")
        raw_profile = fetch(_path(folder, "profile.json"), 65536, entry["profile_file_sha256"])
        profile = _profile(raw_profile)
        raw_history = fetch(_path(folder, "history.csv"), LIMIT, h["history_sha256"])
        raw_market = fetch(_path(folder, "market.csv"), LIMIT, h["market_sha256"])
        # Exact byte-coupled revalidation of existing content-addressed history import.
        expected, projected = _build(raw_history, profile, h["source"], h["as_of"])
        if expected != h or folder.name != digest(encoded(expected)) or projected != raw_market:
            raise ValueError("content-addressed history manifest or market projection mismatch")
        data = parse_market(projected, profile)
        if len(data.snapshot.bars) > MAX_SESSIONS:
            raise ValueError("portfolio audit allows at most 2000 sessions per asset")
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, csv.Error, UnicodeError, RecursionError) as exc:
        # Filesystem exception paths can contain private machine directories; suppress them.
        message = "local input unavailable" if isinstance(exc, OSError) else str(exc)
        out["issues"].append(_issue("history_integrity_failed", message[:500]))
        return out, None
    out["history_integrity_verified"] = True
    days = [str(x.day) for x in data.snapshot.bars]
    observed = dict(zip(days, data.sessions, strict=True))
    available = {}
    history_reader = csv.DictReader(io.StringIO(raw_history.decode("utf-8-sig"), newline=""), strict=True)
    for row in history_reader:
        available[row["date"]] = row["available_at"]
    out.update(
        {
            "history_snapshot": folder.name,
            "history_manifest_sha256": digest(raw_manifest),
            "history_sha256": digest(raw_history),
            "market_sha256": digest(raw_market),
            "profile_file_sha256": digest(raw_profile),
            "profile_sha256": data.profile_sha256,
            "declared_source_and_revision": h["source"],
            "declared_data_source": profile.data_source,
            "declared_rule_source": profile.rule_source,
            "source_kind": profile.source_kind,
            "market": profile.market,
            "instrument": profile.instrument,
            "currency": profile.currency,
            "declared_snapshot_as_of": h["as_of"],
            "latest_declared_available_at": max(available.values()),
            "first_session": days[0],
            "last_session": days[-1],
            "sessions": len(days),
            "price_path_sha256": proportional_price_path(data.snapshot),
        }
    )
    out["declared_availability_verified"] = (
        _utc(h["as_of"]) <= cutoff and max(_utc(x) for x in available.values()) <= cutoff
    )
    if not out["declared_availability_verified"]:
        out["issues"].append(_issue("as_of_mismatch", "snapshot cutoff or declared availability exceeds audit cutoff"))
    out["coverage_matches"] = days[0] == str(first) and days[-1] == str(last)
    if not out["coverage_matches"]:
        out["issues"].append(_issue("coverage_mismatch", "history first/last session differs from declared coverage"))
    if profile.currency != currency:
        out["issues"].append(_issue("currency_mismatch", "asset quote currency differs from declared common currency"))
    try:
        calendar = fetch(_path(root, entry["calendar"]), LIMIT, entry["calendar_sha256"])
        declared, issues = _calendar(calendar, profile, observed)
        out["calendar_sha256"] = digest(calendar)
        out["declared_calendar_sessions"] = len(declared)
        out["calendar_matches"] = not issues
        out["issues"].extend(issues)
    except (ValueError, KeyError, TypeError, OSError, csv.Error, UnicodeError, RecursionError) as exc:
        message = "local calendar unavailable" if isinstance(exc, OSError) else str(exc)
        out["issues"].append(_issue("calendar_integrity_failed", message[:500]))
    blockers = _compatibility(profile, data, raw_market, config)
    out["generic_compatibility"] = {"compatible": not blockers, "blockers": blockers}
    return out, {"days": days, "observed": observed, "available": available}


def _cross(rows, panels):
    issues = []
    source_labels = {}
    identities = {}
    paths = {}
    for row in rows:
        if not row["history_integrity_verified"]:
            continue
        sym = row["symbol"]
        identity = (row["market"], row["instrument"], row["currency"])
        if identity in identities:
            issues.append(
                _issue(
                    "duplicate_declared_instrument",
                    "same declared market/instrument/currency",
                    details={"symbols": [identities[identity], sym]},
                )
            )
        identities[identity] = sym
        path = row["price_path_sha256"]
        if path in paths:
            issues.append(
                _issue(
                    "duplicate_economic_price_path",
                    "exact proportional full-length open/close path",
                    details={"symbols": [paths[path], sym]},
                )
            )
        paths[path] = sym
        source_labels.setdefault(row["declared_source_and_revision"], []).append(sym)
    repeated_source = [sorted(s) for s in source_labels.values() if len(s) > 1]
    if len(panels) != len(rows):
        issues.append(_issue("incomplete_asset_panel", "some local histories failed integrity checks"))
        return issues, repeated_source
    reference = next(iter(panels.values()))
    for sym, pane in panels.items():
        missing = sorted(set(reference["days"]) - set(pane["days"]))
        extra = sorted(set(pane["days"]) - set(reference["days"]))
        if missing or extra:
            issues.append(
                _issue(
                    "dates_not_aligned",
                    "portfolio requires exactly aligned observed sessions",
                    details={
                        "symbol": sym,
                        "missing_count": len(missing),
                        "extra_count": len(extra),
                        "missing_first_20": missing[:20],
                        "extra_first_20": extra[:20],
                    },
                )
            )
        differing = sorted(
            d
            for d in set(reference["observed"]) & set(pane["observed"])
            if reference["observed"][d] != pane["observed"][d]
        )
        if differing:
            issues.append(
                _issue(
                    "utc_sessions_not_synchronized",
                    "generic simultaneous open/close assumption not met",
                    details={"symbol": sym, "count": len(differing), "first_20_dates": differing[:20]},
                )
            )
    if all(p["days"] == reference["days"] for p in panels.values()):
        blocked = []
        days = reference["days"]
        for before, after in pairwise(days):
            latest = max(_utc(p["available"][before]) for p in panels.values())
            earliest = min(_utc(p["observed"][after][0]) for p in panels.values())
            if latest >= earliest:
                blocked.append(after)
        if blocked:
            issues.append(
                _issue(
                    "cross_asset_prior_bar_unavailable",
                    "a prior declared bar is unavailable before earliest next open",
                    details={"count": len(blocked), "first_20_dates": blocked[:20]},
                )
            )
    return issues, repeated_source


def audit(manifest_path: Path):
    path = Path(manifest_path)
    raw, m, config, first, last, cutoff = _manifest(path)
    root = path.parent.resolve()
    rows, panels = [], {}
    total = 0

    def fetch(path, limit, expected=None):
        nonlocal total
        # The remaining total limit also bounds each actual read; failed digest
        # comparisons consume the bytes too, so intentionally malformed tasks
        # cannot evade the aggregate work budget.
        remaining = TOTAL_LIMIT - total
        if remaining <= 0 or (path.is_file() and path.stat().st_size > remaining):
            raise ValueError("aggregate local input byte budget exceeded")
        blob = _read(path, min(limit, remaining))
        total += len(blob)
        if expected is not None and digest(blob) != expected:
            raise ValueError("input SHA-256 mismatch")
        return blob

    for entry in sorted(m["assets"], key=lambda x: x["symbol"]):
        row, panel = _audit_one(entry, root, config, first, last, cutoff, m["currency"], fetch)
        rows.append(row)
        if panel is not None:
            panels[entry["symbol"]] = panel
    issues, repeated_source = _cross(rows, panels)
    locally_valid = not issues and all(not row["issues"] for row in rows)
    compatible = locally_valid and all(row["generic_compatibility"]["compatible"] for row in rows)
    report = {
        "schema": REPORT_SCHEMA,
        "manifest_sha256": digest(raw),
        "manifest": m,
        "status": "locally_compatible" if compatible else "blocked",
        "local_integrity_and_alignment_pass": locally_valid,
        "eligible_for_generic_portfolio": compatible,
        "assets": rows,
        "cross_asset_issues": issues,
        "shared_declared_source_symbol_groups": repeated_source,
        "external_source_verified": False,
        "external_vintage_verified": False,
        "actual_availability_verified": False,
        "external_calendar_verified": False,
        "independence_verified": False,
        "market_execution_certified": False,
        "model_calls": 0,
        "automatic_deployment": False,
        "limitations": [
            "local file/calculation consistency and caller declarations only, not authentic source, point-in-time vintage, or official calendar",
            "shared declared source is disclosed, not proof of dependence; distinct sources and paths are not proof of independence",
            "proportional guard checks exact full-length shapes; approximate or unequal-length overlap is not certified",
            "eligibility only means declared integer-cent, immediate-settlement simulation compatibility; no market execution or A-share T+1 support",
            "no strategy outcome, orders, account access, network fetch, or profit inference",
        ],
    }
    report["report_sha256"] = digest(encoded(report))
    return report


def run(manifest, report, *, verify=False):
    result = audit(Path(manifest))
    raw = encoded(result)
    if len(raw) > REPORT_LIMIT:
        raise ValueError("audit output exceeds bound")
    target = Path(report)
    if verify:
        if _read(target, REPORT_LIMIT) != raw:
            raise ValueError("audit report or inputs changed")
        return {
            "verified": True,
            "report_sha256": result["report_sha256"],
            "eligible_for_generic_portfolio": result["eligible_for_generic_portfolio"],
        }
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    return {
        "report": str(target),
        "status": result["status"],
        "report_sha256": result["report_sha256"],
        "eligible_for_generic_portfolio": result["eligible_for_generic_portfolio"],
    }


def main():
    parser = argparse.ArgumentParser(description="EvoQuant offline multiasset historical data quality audit")
    parser.add_argument("--manifest", type=Path, required=True)
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path)
    output.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        result = run(args.manifest, args.verify or args.out, verify=args.verify is not None)
        print(json.dumps(result, sort_keys=True, ensure_ascii=True))
        return 0
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, csv.Error, RecursionError) as exc:
        parser.exit(2, f"invalid audit input/output: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
