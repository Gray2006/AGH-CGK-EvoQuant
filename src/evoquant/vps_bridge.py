"""EvoQuant host bridge to the isolated, offline-only VPS reference adapter."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, write_report
from .vps_reference.attribution import audit_fills
from .vps_reference.research import digest as reference_digest
from .vps_reference.spot_capture import verify_capture
from .vps_reference.window_validation import multiwindow
from .vps_reliability import multiwindow_strict

INPUT_LIMIT = 32 * 1024 * 1024
SPOT_LEGACY_SCHEMA = "evoquant.vps-spot-reference/1"
SPOT_V2 = "evoquant.vps-spot-reference/2"
SPOT_SCHEMA = "evoquant.vps-spot-reference/3"
AUDIT_SCHEMA = "evoquant.vps-fill-audit/1"


def _bytes(path: Path, limit=INPUT_LIMIT):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("input must be a regular bounded file")
    with path.open("rb") as f:
        blob = f.read(limit + 1)
    if len(blob) > limit:
        raise ValueError("bounded input exceeded")
    return blob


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


def spot_result_bytes(hraw, praw, rraw=None, capture_dir=None, *, schema=SPOT_SCHEMA):
    if (rraw is None) != (capture_dir is None):
        raise ValueError("capture receipt and raw page directory must be supplied together")
    if schema not in {SPOT_LEGACY_SCHEMA, SPOT_V2, SPOT_SCHEMA}:
        raise ValueError("unsupported VPS spot report schema")
    hist, spec = _json(hraw), _json(praw)
    if type(hist) is not dict or type(spec) is not dict:
        raise ValueError("history and plan must be objects")
    origin = {"mode": "declared_local_no_raw_capture", "raw_capture_verified": False}
    if rraw is not None:
        verified = verify_capture(capture_dir, spec, _json(rraw))
        if reference_digest(verified) != reference_digest(hist):
            raise ValueError("raw capture and supplied history differ")
        origin = {
            "mode": "local_raw_capture_reconstructed",
            "raw_capture_verified": True,
            "receipt_sha256": digest(rraw),
        }
    report = multiwindow(hist, spec) if schema == SPOT_LEGACY_SCHEMA else multiwindow_strict(hist, spec, capped=schema == SPOT_SCHEMA)
    return {
        "schema": schema,
        "history_file_sha256": digest(hraw),
        "plan_file_sha256": digest(praw),
        "source": origin,
        "reference": report,
        "engine": "isolated_vps_unit_notional_spot_reference",
        "model_calls": 0,
        "automatic_deployment": False,
        "source_is_not_exchange_attestation": True,
    }


def spot_result(
    history: Path, plan: Path, receipt: Path | None = None, capture_dir: Path | None = None, *, schema=SPOT_SCHEMA
):
    hraw, praw = _bytes(history), _bytes(plan, 65536)
    rraw = _bytes(receipt, 2 * 1024 * 1024) if receipt is not None else None
    return spot_result_bytes(hraw, praw, rraw, capture_dir, schema=schema)


def audit_result_bytes(fraw, craw, praw=None, initial_equity=None):
    r = audit_fills(_json(fraw), _json(craw), _json(praw) if praw else None, initial_equity=initial_equity)
    return {
        "schema": AUDIT_SCHEMA,
        "fills_sha256": digest(fraw),
        "contracts_sha256": digest(craw),
        "provenance_sha256": digest(praw) if praw else None,
        "reference": r,
        "no_account_access": True,
        "not_account_return": True,
    }


def audit_result(fills: Path, contracts: Path, provenance: Path | None = None, initial_equity=None):
    fraw, craw = _bytes(fills), _bytes(contracts, 2 * 1024 * 1024)
    praw = _bytes(provenance, 8 * 1024 * 1024) if provenance else None
    return audit_result_bytes(fraw, craw, praw, initial_equity)


def verify_report(path, expected):
    if _bytes(path, REPORT_LIMIT) != encoded(expected):
        raise ValueError("VPS reference report or inputs changed")
    return {"verified": True, "report_sha256": digest(encoded(expected))}


def demo(folder: Path):
    folder.mkdir(parents=True, exist_ok=False)
    first = datetime(2024, 1, 1, tzinfo=UTC)

    def stamp(i):
        return (first + timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ")

    hist = {}
    for sym, rate in (("BTCUSDT", 0.002), ("ETHUSDT", 0.004), ("SOLUSDT", 0.001)):
        rows, px = [], 100.0
        for i in range(160):
            op = px
            px *= 1 + rate + ((0.02 if i % 2 else -0.02) if sym != "ETHUSDT" else 0)
            rows.append(
                {
                    "t": int((first + timedelta(days=i)).timestamp() * 1000),
                    "o": op,
                    "c": px,
                    "h": max(px, op) * 1.02,
                    "l": min(px, op) * 0.98,
                    "v": 1000.0 + i,
                }
            )
        hist[sym] = rows
    plan = {
        "schema": "vps.spot-research-pilot/1",
        "source": "synthetic",
        "instrument_type": "SPOT",
        "bar": "1Dutc",
        "symbols": {s: s.removesuffix("USDT") + "-USDT" for s in hist},
        "start": stamp(0),
        "train_end": stamp(100),
        "end": stamp(160),
        "holdout_windows": [[stamp(100), stamp(130)], [stamp(130), stamp(160)]],
        "grid": {"take_profit": [0.03, 0.07]},
        "initial": 1000.0,
        "fee_rate": 0.001,
        "slippage_bps": 2.0,
        "stress_multiplier": 2,
        "allow_short": False,
        "funding": None,
        "weights": "VPS frozen default",
    }
    (folder / "history.json").write_bytes(encoded(hist))
    (folder / "plan.json").write_bytes(encoded(plan))
    # Artificial fill exports demonstrate explicit contract face value and unknown sources.
    ct = {
        "A-USDT-SWAP": {"type": "linear", "settle_ccy": "USDT", "ctval_unit": "base", "ctVal": 0.1},
        "B-USDT-SWAP": {"type": "linear", "settle_ccy": "USDT", "ctval_unit": "base", "ctVal": 0.2},
    }
    rows = []
    for i, (sym, gross, fee) in enumerate(
        (("A-USDT-SWAP", 0, -0.05), ("A-USDT-SWAP", 1, -0.05), ("B-USDT-SWAP", -1, -0.05), ("B-USDT-SWAP", 0, 0.02))
    ):
        rows.append(
            {
                "instId": sym,
                "tradeId": str(i),
                "ordId": str(i),
                "ts": 1704067200000 + i * 86400000,
                "fillPx": 100,
                "fillSz": 10,
                "fillPnl": gross,
                "fee": fee,
                "feeCcy": "USDT",
                "pnlCcy": "USDT",
            }
        )
    (folder / "fills.json").write_bytes(encoded(rows))
    (folder / "contracts.json").write_bytes(encoded(ct))
    (folder / "provenance.json").write_bytes(encoded({"1": {"module": "trend", "source": "artificial-decision"}}))
    return {"folder": str(folder), "synthetic": True}


def run_spot(history, plan, out, *, receipt=None, capture_dir=None, verify=False):
    schema = SPOT_SCHEMA
    if verify:
        prior = _json(_bytes(out, REPORT_LIMIT))
        if type(prior) is not dict:
            raise ValueError("invalid VPS spot report")
        schema = prior.get("schema")
    expected = spot_result(history, plan, receipt, capture_dir, schema=schema)
    if verify:
        verification = verify_report(out, expected)
        if schema == SPOT_LEGACY_SCHEMA:
            verification["legacy_schema"] = SPOT_LEGACY_SCHEMA
            verification["legacy_notice"] = "exact historical replay only; stricter input and assessment not applied"
        return verification
    write_report(out, expected)
    return {
        "status": "OFFLINE_REFERENCE",
        "report": str(out),
        "positive_all_stress_windows": expected["reference"]["positive_all_stress_windows"],
        "assessment_status": expected["reference"]["assessment"]["status"],
    }


def run_audit(fills, contracts, out, *, provenance=None, initial_equity=None, verify=False):
    expected = audit_result(fills, contracts, provenance, initial_equity)
    if verify:
        return verify_report(out, expected)
    write_report(out, expected)
    return {"status": "OFFLINE_ATTRIBUTION", "report": str(out)}
