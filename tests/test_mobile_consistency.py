"""Cross-language contract: validate the actual Python scanner report in the mobile JS."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_market_scan import fixture

from evoquant.market_scan import scan

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node required to execute the real mobile validator")
def test_scanner_reports_and_inconsistent_reports(tmp_path):
    # Include partial coverage where rounding to six decimal places is necessary.
    cfg, roster, bars = fixture(count=23, kind="synthetic")
    bar_rows = bars.splitlines()
    partial = b"\n".join(bar_rows[:-1]) + b"\n"
    report = scan(cfg, roster, partial)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8").split("function notice(")[0];
const context = vm.createContext({});
vm.runInContext(source, context);
const r = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const validate = candidate => context.validate(candidate);
assert.equal(validate(r), r);
for (const mutate of [
  x => x.coverage[x.session].coverage = 1,
  x => x.coverage[x.session].missing = 0,
  x => x.coverage[x.session].feature_coverage = 1,
  x => x.coverage_status = "declared_full_roster_covered",
  x => x.sectors[Object.keys(x.sectors)[0]].expected = 6500,
  x => x.features[Object.keys(x.features)[0]].sector = "missing-sector",
  x => x.as_of = "2024-02-31T10:00:00Z",
]) {
  const x = JSON.parse(JSON.stringify(r)); mutate(x);
  assert.throws(() => validate(x));
}
console.log("real Python scanner and seven inconsistent JS inputs checked");
"""
    subprocess.run([NODE, "-e", script, str(ROOT / "src/evoquant/mobile_app/app.js"), str(path)], check=True)
