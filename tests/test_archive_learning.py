from datetime import date, timedelta
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

import pytest
from test_market_scan import raw
from test_online import client, wait_job

from evoquant import market_scan as ms
from evoquant import online
from evoquant.archive_learning import convert
from evoquant.engine import Config
from evoquant.evolution_journal import advance
from evoquant.market import MarketProfile
from evoquant.market_archive import MarketArchive
from evoquant.report import digest, encoded
from evoquant.studio2 import Studio2


def fixture(folder, n=84, *, bad_day=None, issue=None):
    p = folder / "source.sqlite"
    archive = MarketArchive.create(
        p, kind="synthetic", scope="mainboard", source="artificial archive", roster_source="declared artificial roster"
    )
    profile = MarketProfile(
        "CN_A",
        "000001",
        "CNY",
        "fixture",
        "synthetic",
        "artificial archive",
        "ordinary 10% theoretical band",
        "2024-01-01",
        "2025-12-31",
        "100",
        "0.01",
        "1",
        "1",
        "3",
        "8",
        0,
        252,
    )
    day = date(2024, 1, 1)
    price = D(100)
    sessions = []
    for i in range(n):
        while day.weekday() > 4:
            day += timedelta(days=1)
        ds = str(day)
        sessions.append(ds)
        upper = (price * D("1.10")).quantize(D(".01"), rounding=ROUND_HALF_UP)
        lower = (price * D(".90")).quantize(D(".01"), rounding=ROUND_HALF_UP)
        if i == 1:
            op = upper
            close = upper
        elif i == 2:
            op = lower
            close = lower
        else:
            op = price
            close = price + D("0.01")
        status = "normal"
        stamp = ds + "T08:00:00Z"
        u = str(upper)
        if i == bad_day:
            if issue == "band":
                u = str(upper + D("0.01"))
            elif issue == "suspension":
                status = "suspended"
            elif issue == "late":
                stamp = ds + "T11:00:00Z"
        roster = raw(ms.ROSTER, [[ds, "000001", "sector", status, ds + "T07:00:00Z"]])
        bars = raw(
            ms.BARS,
            [
                [
                    ds,
                    "000001",
                    str(op),
                    str(max(op, close)),
                    str(min(op, close)),
                    str(close),
                    "100000",
                    "10000000",
                    u,
                    stamp,
                ]
            ],
        )
        archive.append(ds, ds + ("T11:00:00Z" if issue == "late" and i == bad_day else "T08:30:00Z"), roster, bars)
        price = close
        day += timedelta(days=1)
    return archive, profile, sessions


def test_exact_archive_anchor_bands_and_immutable_input(tmp_path):
    h, p, s = fixture(tmp_path, 8)
    before = digest(h.path.read_bytes())
    first, r = convert(h.path, s[:5], s[4] + "T09:00:00Z", p)
    second, r2 = convert(h.path, s, s[-1] + "T09:00:00Z", p)
    assert len(first.snapshot.bars) == 4 and r["anchor"] == s[0]
    assert first.snapshot.bars == second.snapshot.bars[:4]
    assert not first.execution.sessions[0].buy_allowed and not first.execution.sessions[1].sell_allowed
    assert r["upper_open_blocked"] == r["lower_open_blocked"] == 1
    assert r["captures"] == r2["captures"][:5]
    assert digest(h.path.read_bytes()) == before and not r["is_live_market_certification"]


@pytest.mark.parametrize("issue,match", [("band", "band"), ("suspension", "suspended"), ("late", "late")])
def test_reject_unsafe_data(tmp_path, issue, match):
    h, p, s = fixture(tmp_path, 8, bad_day=4, issue=issue)
    with pytest.raises(ValueError, match=match):
        convert(h.path, s, s[-1] + "T12:00:00Z", p)
    with pytest.raises(ValueError, match="calendar"):
        convert(h.path, s[:3] + s[4:], s[-1] + "T12:00:00Z", p)


def test_resume_preserves_archive_provenance(tmp_path):
    h, p, s = fixture(tmp_path, 84)
    cfg = Config(fee_fixed=p.fixed_fee, fee_bps="0")
    first, r = convert(h.path, s[:61], s[60] + "T09:00:00Z", p)
    journal = tmp_path / "journal.sqlite"
    r1 = advance(journal, first, cfg, train=60, test=22, gap=1, archive_receipt=r)
    grown, r2 = convert(h.path, s, s[-1] + "T09:00:00Z", p)
    r3 = advance(journal, grown, cfg, train=60, test=22, gap=1, archive_receipt=r2)
    assert r1["remaining_sessions"] == 23 and r3["completed_generations"] == 1
    assert r["captures"] == r2["captures"][:61]
    # An otherwise identical price path with changed capture evidence is not a new experiment.
    forged = {**r2, "captures": [dict(c) for c in r2["captures"]]}
    forged["captures"][1]["capture_sha256"] = "f" * 64
    forged["receipt_sha256"] = digest(encoded({k: v for k, v in forged.items() if k != "receipt_sha256"}))
    with pytest.raises(ValueError, match="provenance"):
        advance(journal, grown, cfg, train=60, test=22, gap=1, archive_receipt=forged)
    with pytest.raises(ValueError, match="no silent learning reset"):
        advance(journal, grown, cfg, train=60, test=22, gap=1)
    assert advance(journal, grown, cfg, train=60, test=22, gap=1, archive_receipt=r2)["completed_generations"] == 1


def files(tmp_path):
    h, p, s = fixture(tmp_path, 84)
    profile = tmp_path / "profile.json"
    profile.write_bytes(encoded(p.__dict__))
    calendar = tmp_path / "calendar.json"
    calendar.write_bytes(encoded(s[:61]))
    return {"archive": h.path, "calendar": calendar, "profile": profile}, s


def test_actual_desktop_archive_learning(tmp_path):
    paths, s = files(tmp_path)
    b = Studio2(tmp_path / "work")

    def run():
        t = {k: b._tools._register_selection("archive-strategy-learning", k, p)["token"] for k, p in paths.items()}
        return b.run_action(
            "archive-strategy-learning", {**t, "as_of": s[-1] + "T09:00:00Z", "train": "60", "test": "22"}
        )

    first = run()
    assert first["ok"], first
    assert any(r.get("剩余日线") == 23 for r in first["result"]["rows"])
    paths["calendar"].write_bytes(encoded(s))
    second = run()
    assert second["ok"], second
    assert any(r.get("已完成轮次") == 1 for r in second["result"]["rows"])


def test_actual_online_archive_learning(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    paths, s = files(tmp_path)
    root = tmp_path / "gateway"
    online.initialize(root)
    auth = {"Authorization": "Bearer " + (root / "owner.token").read_text().strip()}
    with client(online.create_app(root)) as c:

        def run(request_id):
            values = {}
            for k, p in paths.items():
                resp = c.post(
                    f"/api/v1/upload/archive-strategy-learning/{k}",
                    headers={**auth, "Content-Type": "application/octet-stream", "x-filename": p.name},
                    content=p.read_bytes(),
                )
                assert resp.status_code == 200, resp.text
                values[k] = resp.json()["id"]
            r = c.post(
                "/api/v1/jobs",
                headers=auth,
                json={
                    "request_id": request_id,
                    "action": "archive-strategy-learning",
                    "values": {**values, "as_of": s[-1] + "T09:00:00Z", "train": "60", "test": "22"},
                },
            )
            assert r.status_code == 200, r.text
            j = wait_job(c, r.json()["id"], auth)
            assert j["status"] == "succeeded", j
            return j["result"]

        x = run("a" * 32)
        assert any(r.get("剩余日线") == 23 for r in x["rows"])
        paths["calendar"].write_bytes(encoded(s))
        y = run("b" * 32)
        assert any(r.get("已完成轮次") == 1 for r in y["rows"])
        z = run("c" * 32)
        assert z["receipt"]["artifact_sha256"] == y["receipt"]["artifact_sha256"]
