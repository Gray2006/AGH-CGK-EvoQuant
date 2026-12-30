"""Run the pinned Shanghai/Shenzhen and US cross-sectional panel studies (requires duckdb)."""

import argparse
import hashlib
from pathlib import Path

import duckdb

from evoquant.panel_research import exposure_path, panel_study
from evoquant.report import encoded

CN = "f05683b79ad06fd54e6ffd645b29f70007c21f4edc27c104e9573f46e3c5e191"
US = "6aea253cd19de60b568143991aaf1fa482456565c389205658d236e595e716cf"


def run(path, market, timing=False):
    import tempfile
    from shutil import copyfileobj
    from zipfile import ZipFile

    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    china = market == "cn"
    if sha != (CN if china else US):
        raise ValueError("unexpected source hash")
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect() as db:
        if china:
            raw = Path(tmp) / "daily.csv"
            with ZipFile(path) as archive, archive.open("20170101-20201016_30m_price.csv") as f, raw.open("wb") as out:
                copyfileobj(f, out)
            sql = r"""select column01::timestamp::date d,column02 s,column03::decimal(20,8) op,
            column04::decimal(20,8) cl,column05::double lo,column06::double hi,column07::double vol,column14='0' active
            from read_csv(?,header=false,all_varchar=true,nullstr='\N')"""
        else:
            raw = path
            sql = """select date::date d,Name s,open::decimal(20,8) op,close::decimal(20,8) cl,
            low::double lo, high::double hi, volume::double vol,true active
            from read_csv(?,header=true,all_varchar=true) where date>='2015' and date<'2018'"""
        db.execute("create table daily as " + sql, [str(raw)])
        total, symbols, unique = db.execute(
            "select count(*),count(distinct s),count(distinct(d,s)) from daily"
        ).fetchone()
        if total != unique:
            raise ValueError("duplicate symbol/session")
        panel = {d: {} for (d,) in db.execute("select distinct d from daily").fetchall()}
        cur = db.execute("""select d,s,op,cl from daily where active and lo>0 and vol>0
                    and op between lo and hi and cl between lo and hi""")
        while batch := cur.fetchmany(20000):
            for d, s, op, cl in batch:
                panel[d][s] = (op, cl)
    if timing:
        return {
            "source_sha256": sha,
            "market": market,
            "simulated_fills": False,
            "ceilings": list(exposure_path(panel)),
        }
    return {
        "market": market,
        "source_sha256": sha,
        "sessions": len(panel),
        "symbols": symbols,
        "rows": total,
        "valid_rows": sum(map(len, panel.values())),
        "exchange_coverage_verified": False,
        "folds": panel_study(panel, 251, 167) if china else panel_study(panel, 250, 168),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=["cn", "us"])
    parser.add_argument("path", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--timing", action="store_true")
    args = parser.parse_args()
    report = run(args.path, args.market, args.timing)
    with args.out.open("xb") as f:
        f.write(encoded(report))
