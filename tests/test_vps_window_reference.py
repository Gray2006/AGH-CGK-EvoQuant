from __future__ import annotations

import copy
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from evoquant.vps_reference.window_validation import multiwindow

DAY = 86400000
T0 = 1704067200000
ROOT = Path(__file__).resolve().parents[1]


def fixture():
    history = {}
    for symbol, rate in [("BTCUSDT", 0.002), ("ETHUSDT", 0.004), ("SOLUSDT", 0.001)]:
        rows, px = [], 100.0
        for i in range(160):
            opening = px
            px *= 1 + rate + ((0.02 if i % 2 else -0.02) if symbol != "ETHUSDT" else 0)
            rows.append(
                {"t": T0 + i * DAY, "o": opening, "c": px, "h": px * 1.02, "l": opening * 0.98, "v": 1000.0 + i}
            )
        history[symbol] = rows

    def label(i):
        return datetime.fromtimestamp((T0 + i * DAY) / 1000, tz=UTC).isoformat().replace("+00:00", "Z")

    plan = {
        "schema": "vps.spot-research-pilot/1",
        "instrument_type": "SPOT",
        "bar": "1Dutc",
        "symbols": {s: s.removesuffix("USDT") + "-USDT" for s in history},
        "start": label(0),
        "train_end": label(100),
        "end": label(160),
        "holdout_windows": [[label(100), label(130)], [label(130), label(160)]],
        "grid": {"take_profit": [0.03, 0.07]},
        "initial": 1000.0,
        "fee_rate": 0.001,
        "slippage_bps": 2.0,
        "stress_multiplier": 2,
        "allow_short": False,
        "funding": None,
        "weights": "VPS frozen default",
    }
    return history, plan


def test_training_only_and_exact_multiwindow_report():
    hist, plan = fixture()
    a = multiwindow(hist, plan)
    assert a["frozen_winner"] is not None
    assert a == multiwindow(hist, plan)
    assert len(a["holdouts"]) == 2
    for pane in a["holdouts"]:
        assert pane["strategy"]["base"]["ledger"]["reconciliation_error"] == pytest.approx(0, abs=1e-8)
        assert pane["comparators"]["cash"]["total_return"] == 0
    assert not a["automatic_deployment"] and not a["external_preregistration"]
    mod = copy.deepcopy(hist)
    mod["ETHUSDT"][101]["c"] *= 0.99
    b = multiwindow(mod, plan)
    assert a["frozen_winner"] == b["frozen_winner"]
    assert a["training_candidates"] == b["training_candidates"]
    assert a["train_sha256"] == b["train_sha256"]
    assert a["holdouts"][0]["holdout_sha256"] != b["holdouts"][0]["holdout_sha256"]
    assert a["holdouts"][1]["holdout_sha256"] == b["holdouts"][1]["holdout_sha256"]


def test_training_abstention_no_outcome_strategy():
    h, p = fixture()
    for rows in h.values():
        for row in rows:
            row.update(o=100.0, h=101.0, l=99.0, c=100.0, v=1000.0)
    r = multiwindow(h, p)
    assert r["frozen_winner"] is None
    assert all(x["strategy"] is None for x in r["holdouts"])
    assert not r["positive_all_stress_windows"]


@pytest.mark.parametrize("change", ["overlap", "gap", "swap", "wrong-symbol", "bad-grid"])
def test_failed_plan_validation(change):
    h, p = fixture()
    if change == "overlap":
        p["holdout_windows"][1][0] = p["holdout_windows"][0][0]
    elif change == "gap":
        p["holdout_windows"][0][1] = p["holdout_windows"][0][0]
    elif change == "swap":
        p["instrument_type"] = "SWAP"
    elif change == "wrong-symbol":
        p["symbols"]["BTCUSDT"] = "BTC-USDT-SWAP"
    elif change == "bad-grid":
        p["grid"] = {"take_profit": [0.03] * 65}
    with pytest.raises(ValueError):
        multiwindow(h, p)


def test_cli_exact_verification_and_no_overwrite(tmp_path):
    h, p = fixture()
    history, plan, report = [tmp_path / f"{n}.json" for n in ("history", "plan", "report")]
    history.write_text(json.dumps(h))
    plan.write_text(json.dumps(p))
    args = [
        sys.executable,
        "-m",
        "evoquant.vps_reference.window_validation",
        "--history",
        str(history),
        "--plan",
        str(plan),
        "--output",
        str(report),
    ]
    opts = {"cwd": ROOT, "env": {"PYTHONPATH": str(ROOT / "src")}, "capture_output": True, "text": True}
    assert subprocess.run(args, check=False, **opts).returncode == 0
    assert subprocess.run(args, check=False, **opts).returncode != 0
    assert subprocess.run([*args, "--verify"], check=False, **opts).returncode == 0
    r = json.loads(report.read_text())
    r["eligible_count"] += 1
    report.write_text(json.dumps(r))
    assert subprocess.run([*args, "--verify"], check=False, **opts).returncode != 0


def test_private_capture_verifier(tmp_path):
    import hashlib

    from evoquant.vps_reference.spot_capture import SOURCE, verify_capture

    h, p = fixture()
    p["source"] = SOURCE
    pages = []
    for s, rows in h.items():
        cursor = T0 + 160 * DAY
        for n, group in enumerate((rows[-100:], rows[:-100])):
            data = [
                [str(r["t"]), *[str(r[k]) for k in ("o", "h", "l", "c", "v")], "0", "0", "1"] for r in reversed(group)
            ]
            raw = json.dumps({"code": "0", "data": data}).encode()
            name = f"{s}-{n}.json"
            (tmp_path / name).write_bytes(raw)
            pages.append(
                {
                    "symbol": s,
                    "instrument": p["symbols"][s],
                    "filename": name,
                    "url": f"{SOURCE}?instId={p['symbols'][s]}&bar=1Dutc&limit=100&after={cursor}",
                    "retrieved_at_utc": "2025-01-01T00:00:00Z",
                    "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                    "rows": len(group),
                }
            )
            cursor = group[0]["t"]
    receipt = {
        "pages": pages,
        "history_file_sha256": hashlib.sha256(
            json.dumps(h, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    assert verify_capture(tmp_path, p, receipt) == h
    broken = copy.deepcopy(receipt)
    broken["pages"][0]["url"] = broken["pages"][0]["url"].replace("www.okx.com", "example.org")
    with pytest.raises(ValueError, match="origin"):
        verify_capture(tmp_path, p, broken)
    broken = copy.deepcopy(receipt)
    broken["pages"].pop()
    with pytest.raises(ValueError, match="pagination"):
        verify_capture(tmp_path, p, broken)
    page = pages[0]
    path = tmp_path / page["filename"]
    original = path.read_bytes()
    path.write_bytes(original + b" ")
    with pytest.raises(ValueError, match="digest"):
        verify_capture(tmp_path, p, receipt)
    altered = json.loads(original)
    altered["data"][0][-1] = "0"
    raw = json.dumps(altered).encode()
    path.write_bytes(raw)
    page.update(bytes=len(raw), raw_sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(ValueError, match="unclosed"):
        verify_capture(tmp_path, p, receipt)
