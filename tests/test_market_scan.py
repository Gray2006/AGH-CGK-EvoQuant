from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta

import pytest

from evoquant import market_scan as s
from evoquant.cli import main
from evoquant.report import encoded


def raw(fields, rows):
    f = io.StringIO(newline="")
    w = csv.writer(f, lineterminator="\n")
    w.writerow(fields)
    w.writerows(rows)
    return f.getvalue().encode()


def rows(blob):
    return list(csv.reader(io.StringIO(blob.decode())))[1:]


def dates(n):
    day = date(2024, 1, 2)
    output = []
    while len(output) < n:
        if day.weekday() < 5:
            output.append(day.isoformat())
        day += timedelta(days=1)
    return output


def fixture(n=22, count=20, kind="sample", scope="mainboard"):
    sessions = dates(n)
    cfg = {"schema": s.SCHEMA, "as_of": sessions[-1] + "T10:00:00Z", "sessions": sessions, "scope": scope,
           "dataset_kind": kind, "source": "synthetic fixture", "roster_source": "synthetic point-in-time roster"}
    roster, bars = [], []
    symbols = [str(600001+i) for i in range(count)]
    prices = {symbol: 10. for symbol in symbols}
    for ix,d in enumerate(sessions):
        for j,sym in enumerate(symbols):
            sector = f"sector-{j % 4}"
            # Persistent labelled event groups, varied sector exposure and low/high closes.
            r = (.10 if j % 4 == 0 else .065 if j % 4 == 1 else -.012 if j % 4 == 2 else .01)
            if j % 4 != 0:
                r += ((ix+j) % 3 - 1) * .001
            prev = prices[sym]
            hi_limit = round(prev * 1.1, 6)
            close = min(hi_limit, round(prev * (1+r), 6))
            op = round(prev, 6)
            high = min(hi_limit, round(max(op,close)*1.001, 6))
            low = round(min(op,close)*.999, 6)
            volume = 100000 + (j % 11)*1000 + (ix % 5)*5000
            roster.append([d,sym,sector,"normal",d+"T01:00:00Z"])
            bars.append([d,sym,f"{op:.6f}",f"{high:.6f}",f"{low:.6f}",f"{close:.6f}",str(volume),
                         f"{volume*close:.2f}",f"{hi_limit:.6f}",d+"T07:30:00Z"])
            prices[sym] = close
    return cfg, raw(s.ROSTER,roster), raw(s.BARS,bars)


def latest(r, target="limit_touch"):
    return {f["symbol"]:{**f, **r["features"][f["symbol"]]} for f in r["rankings"][target]}


def test_cross_section_and_sector_peer_features_complete():
    cfg, roster, bars = fixture()
    report = s.scan(cfg,roster,bars)
    assert report["coverage_status"] == "sample_or_incomplete_roster"
    assert report["coverage"][cfg["sessions"][-1]]["feature_ready"] == 20
    assert all(len(report["rankings"][t]) == 20 for t in s.TARGETS)
    assert all(v["historical_calibrated_estimate"] is None for v in latest(report).values())
    assert all(m["status"]=="sample_only_no_calibration" for m in report["models"].values())
    first=latest(report)["600001"]["factors"]
    assert first["sector_limit_rate"]==1.0 and first["sector_breadth"]==1.0
    assert latest(report)["600003"]["factors"]["sector_breadth"]==0.0
    assert first["sector_relative"]>0
    assert report["model_tokens"] == 0
    assert any(latest(report,"limit_touch")[k]["score"] != latest(report,"close_ge5")[k]["score"] for k in latest(report))


def test_own_return_excluded_from_sector_peer_factors():
    cfg, roster, bars = fixture()
    prior=s.scan(cfg,roster,bars)
    values=rows(bars)
    for row in values:
        if row[:2]==[cfg["sessions"][-1],"600001"]:
            op=float(row[2]);row[3]=f"{op:.6f}";row[4]=f"{op*.99:.6f}";row[5]=f"{op*.99:.6f}"
    changed=s.scan(cfg,roster,raw(s.BARS,values))
    a,b=latest(prior)["600001"]["factors"],latest(changed)["600001"]["factors"]
    for k in ("sector_return","sector_breadth","sector_limit_rate","sector_relative","market_breadth"):
        assert a[k] == b[k]
    assert a["stock_relative"] != b["stock_relative"]


def test_late_price_payload_does_not_change_signals_and_missing_coverage_blocks():
    cfg, roster, bars=fixture(count=40)
    values=rows(bars)
    for r in values:
        if r[:2]==[cfg["sessions"][-1],"600001"]:
            r[-1]=cfg["sessions"][-1]+"T11:00:00Z"
    first=s.scan(cfg,roster,raw(s.BARS,values))
    for r in values:
        if r[:2]==[cfg["sessions"][-1],"600001"]:
            r[2:9]=["UNAVAILABLE"]*7
    second=s.scan(cfg,roster,raw(s.BARS,values))
    assert first["rankings"]==second["rankings"]
    assert first["price_sha256"]!=second["price_sha256"]
    assert "600001" not in latest(first)
    last=cfg["sessions"][-1]
    values=[r for r in values if not (r[0]==last and r[1] in {"600002","600003"})]
    report=s.scan(cfg,roster,raw(s.BARS,values))
    assert report["coverage"][last]["coverage"]==.925
    assert not latest(report)


def test_missing_prior_session_resets_history():
    cfg, roster,bars=fixture(count=40)
    values=[r for r in rows(bars) if r[:2]!=[cfg["sessions"][-3],"600001"]]
    report=s.scan(cfg,roster,raw(s.BARS,values))
    assert "600001" not in latest(report)
    assert "600002" in latest(report)


def test_filter_mainboard_st_suspended_and_no_small_sector():
    cfg, roster,bars=fixture(count=40)
    r=rows(roster);b=rows(bars)
    mapping={"600001":"300001","600002":"688001","600003":"920001"}
    for x in r:
        x[1]=mapping.get(x[1],x[1])
        if x[1]=="600005":
            x[3]="st"
        if x[1]=="600006":
            x[3]="suspended"
        if x[1]=="600007":
            x[2]="alone"
    for x in b:
        x[1]=mapping.get(x[1],x[1])
    out=s.scan(cfg,raw(s.ROSTER,r),raw(s.BARS,b))
    assert not ({"300001","688001","920001","600005","600006","600007"} & latest(out).keys())
    cfg["scope"]="all"
    out=s.scan(cfg,raw(s.ROSTER,r),raw(s.BARS,b))
    assert {"300001","688001","920001"}<=latest(out).keys()
    assert "600005" not in latest(out)


def test_distinct_label_targets_use_next_session_declared_limit():
    a=s.Bar(10,10,10,10,1,1,11)
    b=s.Bar(10,11,9,10.4,1,1,11)
    assert s._labels("X",{"X":a},{"X":b})=={"limit_touch": 1,"limit_close": 0,"intraday_ge5": 1,"close_ge5": 0}
    c=s.Bar(10,11,9,10.5,1,1,None)
    assert s._labels("X",{"X":a},{"X":c})=={"limit_touch": None,"limit_close": None,"intraday_ge5": 1,"close_ge5": 1}


def test_training_has_disjoint_date_blocks_and_synthetic_never_exposes_probability():
    cfg,r,b=fixture(n=70,count=24,kind="synthetic")
    out=s.scan(cfg,r,b)
    for m in out["models"].values():
        blocks=m["feature_dates"]
        assert blocks[0][-1]<blocks[1][0]<blocks[2][0]
        sessions=cfg["sessions"]
        assert sessions.index(blocks[1][0])-sessions.index(blocks[0][-1])>=2
        assert sessions.index(blocks[2][0])-sessions.index(blocks[1][-1])>=2
        assert m["status"] in ("validated_on_declared_history","holdout_gate_failed")
        assert m["observed_dates"][0]>=18
        assert all(x>25 for x in m["sample_counts"])
        assert "holdout" in m
    assert all(v["historical_calibrated_estimate"] is None for t in s.TARGETS for v in out["rankings"][t])


def test_small_declared_full_panel_cannot_be_marketwide_or_calibrated():
    cfg,r,b=fixture(n=55,kind="declared_full")
    out=s.scan(cfg,r,b)
    assert out["coverage_status"]=="sample_or_incomplete_roster"
    assert all(m["status"]!="validated_on_declared_history" for m in out["models"].values())


@pytest.mark.parametrize("mutate",["duplicate","outside","known_late","future","close_early","ohlc","upper"])
def test_input_invalid_cases_reject(mutate):
    cfg,r,b=fixture()
    rr,bb=rows(r),rows(b)
    if mutate=="duplicate":
        bb.append(bb[0])
    elif mutate=="outside":
        bb[0][1]="600099"
    elif mutate=="known_late":
        rr[0][-1]=rr[0][0]+"T11:00:00Z"
    elif mutate=="future":
        cfg["as_of"]=cfg["sessions"][-1]+"T06:00:00Z"
    elif mutate=="close_early":
        bb[0][-1]=bb[0][0]+"T06:00:00Z"
    elif mutate=="ohlc":
        bb[0][4]="999"
    elif mutate=="upper":
        bb[0][-2]="1"
    with pytest.raises(ValueError):
        s.scan(cfg,raw(s.ROSTER,rr),raw(s.BARS,bb))


def test_tied_percentiles_are_not_symbol_order():
    assert s._percentiles([1.,1.,1.])==[.5,.5,.5]
    assert s._percentiles([3.,1.,1.,2.])==[1.,1/6,1/6,2/3]


def test_cli_actual_main_entry_and_exact_replay(tmp_path, capsys):
    cfg,r,b=fixture()
    manifest,roster,bars,out=[tmp_path/f for f in ("manifest.json","roster.csv","bars.csv","report.json")]
    manifest.write_bytes(encoded(cfg)); roster.write_bytes(r); bars.write_bytes(b)
    args=["market-scan","--manifest",str(manifest),"--roster",str(roster),"--bars",str(bars)]
    assert main(args+["--out",str(out)])==0
    assert json.loads(out.read_bytes())["schema"]==s.REPORT
    assert main(args+["--verify",str(out)])==0
    assert "VERIFIED" in capsys.readouterr().out
    assert main(args+["--out",str(out)])!=0
    out.write_bytes(b"{}")
    assert main(args+["--verify",str(out)])!=0


def test_row_permutation_preserves_scores_and_sector_evidence():
    cfg,r,b=fixture()
    a=s.scan(cfg,r,b)
    z=s.scan(cfg,raw(s.ROSTER,list(reversed(rows(r)))),raw(s.BARS,list(reversed(rows(b)))))
    assert a["rankings"]==z["rankings"] and a["sectors"]==z["sectors"]
    assert a["price_sha256"]!=z["price_sha256"]


def test_holdout_labels_cannot_retrain_or_recalibrate_model():
    cfg,r,b=fixture(n=70,count=24,kind="synthetic")
    sessions,roster,data,late=s._load(cfg,r,b)
    feats,coverage,_=s._market_features(cfg,sessions,roster,data,late)
    old,_=s._training(cfg,sessions,feats,coverage,data,"close_ge5")
    # Change exclusively untouched holdout outcomes, retaining the already frozen features.
    idx=sessions.index(old["feature_dates"][2][0])
    for day in sessions[idx+1:]:
        data[day]={sym:s.Bar(x.opening,x.high,x.low,x.opening,x.volume,x.amount,x.upper)
                   for sym,x in data[day].items()}
    # Preserve both classes in holdout so metrics can still be evaluated.
    for day in sessions[idx+1:]:
        for sym,x in list(data[day].items())[::4]:
            data[day][sym]=s.Bar(x.opening,x.high,x.low,x.opening*1.1,x.volume,x.amount,x.upper)
    new,_=s._training(cfg,sessions,feats,coverage,data,"close_ge5")
    assert old["weights"]==new["weights"]
    assert old["calibration_rates"]==new["calibration_rates"]
    assert old["holdout"]!=new["holdout"]


def test_calibration_rejects_high_row_count_from_one_day():
    feat=s.Feature("600001","sector",tuple(.5 for _ in s.FEATURES),tuple(.5 for _ in s.FEATURES))
    w=[0.]*(len(s.FEATURES)+1)
    rates,counts,days=s._calibrate(w,[("2024-01-02",feat,j%2) for j in range(100)])
    assert counts[2]==100 and days[2]==1 and rates[2] is None


def test_studio_action_uses_same_actual_scanner_and_local_file_scope(tmp_path):
    from evoquant.studio2 import Studio2
    from evoquant.studio2_tools import ACTIONS

    cfg,r,b=fixture()
    paths={k:tmp_path/f for k,f in (("scan_manifest","config.json"),("scan_roster","roster.csv"),("scan_bars","bars.csv"))}
    for path,blob in zip(paths.values(),(encoded(cfg),r,b),strict=True):
        path.write_bytes(blob)
    w=Studio2(tmp_path/"work")
    assert ACTIONS["market-scan"].tool=="strategy"
    assert not w.run_action("market-scan",{k:str(v) for k,v in paths.items()})["ok"]
    choices={k:w._tools._register_selection("market-scan",k,v)["token"] for k,v in paths.items()}
    result=w.run_action("market-scan",choices)
    assert result["ok"], result
    assert result["result"]["data"]["ranked_count"]==20
    assert not result["result"]["data"]["verified"]
    assert len(result["result"]["rows"])==20
    path=tmp_path/"work"/"studio2-managed"/result["result"]["data"]["path"]
    assert json.loads(path.read_bytes())==s.scan(cfg,r,b)
    token=w._tools._register_selection("market-scan","scan_report",path)["token"]
    checked=w.run_action("market-scan",{**choices,"scan_report":token})
    assert checked["ok"] and checked["result"]["data"]["verified"]


def daily_fixture(root):
    from datetime import datetime

    config, roster, bars = fixture()
    day = dates(23)[-1]
    (root / "calendar.json").write_bytes(encoded(dates(23)))
    folder = root / config["sessions"][-1]
    folder.mkdir()
    (root / day).mkdir()
    (folder / "manifest.json").write_bytes(encoded(config))
    (folder / "roster.csv").write_bytes(roster)
    (folder / "bars.csv").write_bytes(bars)
    return folder, day, datetime.fromisoformat(day + "T09:00:00+08:00")


def test_daily_session_isolation_and_alerts(tmp_path):
    from unittest.mock import patch

    from evoquant.cn_daily import run
    from evoquant.studio2 import Studio2

    folder, day, now = daily_fixture(tmp_path)
    pre = run(tmp_path, now)
    assert pre["candidates"] and pre["basis"] == folder.name and pre["phase"] == "盘前"
    assert not pre["full_declared"]
    assert run(tmp_path, now.replace(hour=12))["phase"] == "休市"
    with pytest.raises(ValueError):
        run(tmp_path, now.replace(hour=16))
    packet = {
        "holdings": ["600003", "600004"],
        "quotes": {
            "600003": {"at": day + "T02:00:00Z", "last": "9.6", "high": "10", "prev_close": "10"},
            "600004": {"at": day + "T02:00:01Z", "last": "15", "high": "15", "prev_close": "10"},
        },
    }
    (tmp_path / day / "quotes.json").write_bytes(encoded(packet))
    live = run(tmp_path, now.replace(hour=10))
    assert live["candidates"] == pre["candidates"]
    assert len([a for a in live["alerts"] if a["symbol"] == "600003"]) == 2
    assert [a["reason"] for a in live["alerts"] if a["symbol"] == "600004"] == ["行情过期或时间异常"]
    b = Studio2(tmp_path / "work")
    token = b._tools._register_selection("cn-daily", "folder", tmp_path)["token"]
    with patch("evoquant.cn_daily.datetime") as clock:
        clock.now.return_value = now.replace(hour=10)
        clock.fromisoformat.side_effect = type(now).fromisoformat
        out = b.run_action("cn-daily", {"folder": token})
    assert out["ok"], out
    assert out["result"]["data"]["phase"] == "盘中"


def test_daily_weak_market_holdings_and_cutoff(tmp_path):
    from evoquant.cn_daily import run

    folder, day, now = daily_fixture(tmp_path)
    r = run(tmp_path, now)
    symbol = r["candidates"][0]["symbol"]
    (tmp_path / day / "holdings.json").write_bytes(encoded({"at": day + "T00:00:00Z", "symbols": [symbol]}))
    assert all(x["symbol"] != symbol for x in run(tmp_path, now)["candidates"])
    post = now.replace(hour=18) - timedelta(days=(now.date() - date.fromisoformat(folder.name)).days)
    assert run(tmp_path, post)["phase"] == "盘后"
    with pytest.raises(ValueError, match="尚未发布"):
        run(tmp_path, post.replace(hour=16))
    path = folder / "bars.csv"
    records = rows(path.read_bytes())
    for row in records:
        if row[0] == folder.name:
            row[4] = row[5] = str(round(float(row[2]) * 0.95, 6))
    path.write_bytes(raw(s.BARS, records))
    assert "弱市" in run(tmp_path, now)["reason"]


def test_daily_missing_feed_and_dedup(tmp_path, capsys):
    from evoquant.cn_daily import run, save

    _, day, now = daily_fixture(tmp_path)
    live = run(tmp_path, now.replace(hour=10))
    assert "不可用" in live["alerts"][0]["reason"]
    save(live, tmp_path)
    save(live, tmp_path)
    assert capsys.readouterr().out.count("预警") == 1
    assert (tmp_path / (day + "-盘中.json")).exists()


def test_forward_maturities_and_restart(tmp_path):
    from datetime import datetime

    from evoquant.cn_daily import run

    calendar = dates(23)
    (tmp_path / "calendar.json").write_bytes(encoded(calendar))
    out = tmp_path / "reports"
    for n in range(13, 24):
        cfg, roster, bars = fixture(n)
        day = calendar[n - 1]
        folder = tmp_path / day
        folder.mkdir()
        (folder / "manifest.json").write_bytes(encoded(cfg))
        (folder / "roster.csv").write_bytes(roster)
        (folder / "bars.csv").write_bytes(bars)
        if n == 14:
            pre = run(tmp_path, datetime.fromisoformat(day + "T09:00:00+08:00"), tracking=out)
            assert pre["tracking"]["today"] == []
        now = datetime.fromisoformat(day + "T18:01:00+08:00")
        result = run(tmp_path, now, tracking=out)
        if n == 13:
            assert not result["tracking"]["today"]
        if n == 14:
            records = result["tracking"]["today"]
            assert {r["phase"] for r in records} == {"盘前", "盘后"}
            assert all(r["horizon"] == 1 for r in records)
            assert all(r["return"] == pytest.approx(r["close"] / r["entry"] - 1) for r in records)
    assert run(tmp_path, now, tracking=out) == result
    assert {r["horizon"] for r in result["tracking"]["today"]} == {1, 3, 5, 10}
    assert all(r["n"] for r in result["tracking"]["summary"])
    past = run(tmp_path, datetime.fromisoformat(calendar[12] + "T18:01:00+08:00"), tracking=out)
    assert not any(r["n"] for r in past["tracking"]["summary"])


def test_forward_missing_and_shadow():
    from evoquant.cn_tracking import observe, shadow

    assert "return" not in observe([None])
    assert "return" not in observe([(10, 10, 10)])
    assert "return" not in observe([(10, 11, 12), None])
    row = observe([(10, 12, 13), (12, 9, 13)])
    assert row["drawdown"] == 0.25 and row["return"] == pytest.approx(-0.1)
    data = [
        {
            "session": i,
            "maturity": i + 5,
            "horizon": 5,
            "score": j,
            "momentum5": 1 - j,
            "volume_ratio": 1,
            "return": j * 0.03,
        }
        for i in range(20)
        for j in (0, 1)
    ]
    assert not shadow(data[:-2])["weights"]
    w = shadow(data)["weights"]
    assert sum(w.values()) == pytest.approx(1) and w["score"] > w["momentum5"]

    more = [dict(r, session=r["session"] + 20, maturity=r["maturity"] + 20) for r in data]
    assert shadow(data + more[:10])["validation_days"] == 0
    assert shadow(data + more[:12])["validation_days"] == 1


def test_forward_missed_session_and_frozen_list(tmp_path):
    from datetime import datetime

    from evoquant.cn_daily import run

    calendar = dates(17)
    (tmp_path / "calendar.json").write_bytes(encoded(calendar))
    out = tmp_path / "reports"
    for n in (14, 16, 17):
        cfg, roster, bars = fixture(n)
        day = calendar[n - 1]
        folder = tmp_path / day
        folder.mkdir()
        (folder / "manifest.json").write_bytes(encoded(cfg))
        (folder / "roster.csv").write_bytes(roster)
        (folder / "bars.csv").write_bytes(bars)
        now = datetime.fromisoformat(day + "T18:01:00+08:00")
        result = run(tmp_path, now, tracking=out)
    stats = {(s["phase"], s["horizon"]): s for s in result["tracking"]["summary"]}
    assert stats["盘后", 1]["skipped"] > 0
    assert stats["盘后", 3]["missing"] > 0 and not stats["盘后", 3]["n"]
    assert stats["盘后", 5]["pending"] > 0
    (folder / "bars.csv").write_bytes(bars.replace(b"\n", b"\r\n"))
    with pytest.raises(ValueError, match="冻结"):
        run(tmp_path, now, tracking=out)


def test_forward_memory_uses_supported_runtime_and_is_idempotent(tmp_path, monkeypatch):
    agh_cgk = pytest.importorskip("agh_cgk")
    from evoquant.cn_tracking import remember

    db = tmp_path / "forward.sqlite"
    row = {
        "checked": "2026-01-05T18:00:00+08:00",
        "session": "2026-01-05",
        "phase": "盘后",
        "symbol": "600001",
        "horizon": 1,
        "status": "已观察",
        "return": 0.01,
        "drawdown": 0.02,
        "score": 65,
        "momentum5": 0.03,
        "volume_ratio": 1.2,
    }
    assert remember(db, "test-fixture", [row]) == "CGK 已记忆"
    assert remember(db, "test-fixture", [row]) == "CGK 已记忆"
    with pytest.raises(ValueError, match="跟踪记录不一致"):
        remember(db, "test-fixture", [{**row, "return": 0.02}])
    monkeypatch.setattr(agh_cgk, "__version__", "1.4.1")
    unsupported = tmp_path / "unsupported.sqlite"
    assert remember(unsupported, "test-fixture", [row]) == "CGK 版本不匹配"
    assert not unsupported.exists()
