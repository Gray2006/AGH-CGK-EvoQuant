import json
from copy import deepcopy

import pytest
from test_intraday_snapshot import fixture
from test_market_scan import raw

from evoquant import intraday_snapshot as snap
from evoquant import market_scan as ms
from evoquant import snapshot_import as si
from evoquant.cli import main
from evoquant.market_audit_ui import rows


def _export(quotes, mode="utc"):
    records = []
    for d, s, batch, stamp, *prices in quotes:
        t = stamp if mode == "utc" else d + " 09:59:50"
        records.append([s + "." + batch, *prices, t])
    return records


def test_normalization_matches_canonical_and_binds_provider_input():
    c, r, q = fixture()
    v = _export(q)
    a = si.normalize(c, raw(ms.ROSTER, r), raw(si.VENDOR, v), "utc")
    assert a["snapshots.csv"] == raw(snap.BAR, sorted(q, key=lambda x: (x[2], x[1])))
    b = si.normalize(c, raw(ms.ROSTER, r), raw(si.VENDOR, _export(q, "china-local")), "china-local")
    assert a["snapshots.csv"] == b["snapshots.csv"] and a["snapshot-report.json"] == b["snapshot-report.json"]
    rec = json.loads(b["receipt.json"])
    assert rec["normalized_rows"] == 1000 and not rec["provider_access_verified"]
    assert not rec["finalized_daily_research_eligible"] and rec["state"] == "live_display_snapshot"
    assert rows({**json.loads(a["snapshot-report.json"]), "sectors": {}})[0]["数据时点(UTC)"] == c["as_of"]


def test_excluded_nonmainboard_not_used_and_missing_batch_not_repaired():
    c, r, q = fixture()
    v = _export(q[:500])
    v.append(["300001.SZ", "10", "10", "11", "9", "11", "1000", "10000", "irrelevant excluded"])
    c["batches"][1] = {"id": "SZ", "status": "failed", "requested_at": None, "received_at": None}
    a = si.normalize(c, raw(ms.ROSTER, r), raw(si.VENDOR, v), "utc")
    rec = json.loads(a["receipt.json"])
    assert rec["excluded_other_market_rows"] == 1 and rec["normalized_rows"] == 500
    report = json.loads(a["snapshot-report.json"])
    assert report["market"]["missing"] == 500 and report["market"]["breadth"] is None


def test_invalid_timestamp_suffix_duplicate_or_unknown_security_rejected():
    c, r, q = fixture()
    v = _export(q)
    for field, value in [(0, "600001.SZ"), (0, "600999.SH"), (8, "09:59:50"), (8, "2026-01-05T02:00:01Z")]:
        x = deepcopy(v)
        x[0][field] = value
        with pytest.raises(ValueError):
            si.normalize(c, raw(ms.ROSTER, r), raw(si.VENDOR, x), "utc")
    with pytest.raises(ValueError):
        si.normalize(c, raw(ms.ROSTER, r), raw(si.VENDOR, [*v, v[0]]), "utc")


def test_cli_exact_no_overwrite_and_tamper(tmp_path):
    c, r, q = fixture(kind="synthetic")
    m, rp, v, o = [tmp_path / x for x in ("m.json", "r.csv", "v.csv", "out")]
    m.write_text(json.dumps(c))
    rp.write_bytes(raw(ms.ROSTER, r))
    v.write_bytes(raw(si.VENDOR, _export(q)))
    cmd = ["snapshot-import", "--manifest", str(m), "--roster", str(rp), "--vendor", str(v), "--timestamp-mode", "utc"]
    assert main([*cmd, "--out", str(o)]) == 0
    assert main([*cmd, "--out", str(o)]) == 2
    assert main([*cmd, "--verify", str(o)]) == 0
    (o / "receipt.json").write_text("{}")
    assert main([*cmd, "--verify", str(o)]) == 2
