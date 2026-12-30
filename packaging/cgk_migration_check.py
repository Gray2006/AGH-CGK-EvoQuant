"""Exercise exact independently loaded CGK runtimes, not mocked versions."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
from pathlib import Path

WORKER = r"""
import json,sys
from pathlib import Path
from agh_cgk import __version__ as version
from evoquant.data import synthetic
from evoquant.engine import Config
from evoquant.research import research,audit_screening
from evoquant.factor_exploration import exploration_catalog
from evoquant.desktop_service import explore_family,reopen_exploration
from evoquant.report import encoded
root=Path(sys.argv[1]); stage=sys.argv[2]; snap=synthetic(); cfg=Config()
r=research(snap,root/'research.sqlite',budget=2 if stage in ('seed','resume') else 0)
# Actual desktop path, including immutable manifest/version selection.
x=explore_family(root/'workspace',None,None,encoded(exploration_catalog()).decode(),cfg,budget=2 if stage=='seed' else 3 if stage=='resume' else 0)
if stage=='audit':
    assert audit_screening(snap,root/'research.sqlite',cfg,r)>0
    assert reopen_exploration(x['path'])['verified']
print(json.dumps({'version':version,'identity':r['identity'],'active':r['runtime_cgk_version'],'project':r['project'],'new_training':r['new_training_backtests'],'new_holdout':r['new_holdout_backtests'],'trials':r['trial_count'],'explore_path':x['path'].name,'explore_manifest':x['report']['manifest'],'explore_active':x['report']['runtime_cgk_version'],'new_probes':x['report']['new_probes'],'probes':x['report']['probes'],'chain':x['report']['training_receipt_sha256']}))
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old-python", required=True)
    p.add_argument("--new-python", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--old-version", choices=("1.2.0", "1.3.0"), default="1.2.0")
    p.add_argument("--new-version", choices=("1.3.0", "1.4.0"), default="1.4.0")
    p.add_argument("--old-path", default="")
    p.add_argument("--new-path", default="")
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=False)
    root = a.out.resolve()
    src = Path(__file__).resolve().parents[1] / "src"

    def run(python, extra, stage, scope):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(src), extra]), "PYTHONUTF8": "1"}
        p = subprocess.run(
            [python, "-c", WORKER, str(scope), stage], env=env, capture_output=True, check=True, text=True, timeout=180
        )
        return json.loads(p.stdout)

    outcomes = []
    for first, second, path1, path2, expected1, expected2 in (
        (a.old_python, a.new_python, a.old_path, a.new_path, a.old_version, a.new_version),
        (a.new_python, a.old_python, a.new_path, a.old_path, a.new_version, a.old_version),
    ):
        scope = root / f"{expected1}-to-{expected2}"
        scope.mkdir()
        seed = run(first, path1, "seed", scope)
        resumed = run(second, path2, "resume", scope)
        before = run(second, path2, "audit", scope)
        after = run(first, path1, "audit", scope)
        assert seed["version"] == expected1 and resumed["version"] == expected2
        for key in ("identity", "project", "explore_path", "explore_manifest"):
            assert seed[key] == resumed[key] == before[key] == after[key], key
        assert seed["identity"]["cgk_version"] == expected1 and resumed["active"] == expected2
        assert resumed["new_training"] == 2 and resumed["trials"] == 4
        assert resumed["new_probes"] == 3 and len(resumed["probes"]) == 5
        assert resumed["probes"][:2] == seed["probes"]
        assert before["new_training"] == after["new_training"] == before["new_holdout"] == after["new_holdout"] == 0
        assert (
            before["new_probes"] == after["new_probes"] == 0 and before["chain"] == after["chain"] == resumed["chain"]
        )
        with sqlite3.connect(scope / "research.sqlite") as db:
            assert db.execute("select count(*) from attempts").fetchone()[0] == 4
            assert db.execute("select count(*) from eq_final").fetchone()[0] == 1
        assert len(list((scope / "workspace").glob("explore-*"))) == 1
        outcomes.append(
            {
                "from": expected1,
                "to": expected2,
                "recorded_trials": 4,
                "recorded_probes": 5,
                "same_project": True,
                "same_workspace": True,
                "same_chain": True,
                "audit_new_training": 0,
                "audit_new_probes": 0,
            }
        )
    receipt = {
        "schema": "evoquant.cgk-migration-check/1",
        "scope": "actual independently imported CGK runtimes with synthetic test inputs; not market or deployment validation",
        "outcomes": outcomes,
    }
    (root / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
