import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from evoquant import evolution_journal as ej
from evoquant.engine import Config
from evoquant.market import FIELDS, mechanism_fixtures, parse_market
from evoquant.promotion_review import main, review, verify
from evoquant.report import encoded


class SimulatedClock(datetime):
    """Test-only host clock; positive fixtures are not real prospective evidence."""

    instant = datetime(2020, 1, 1, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


def market_at(n, *, repeated=False, decline=False):
    profile, _ = mechanism_fixtures()["US_EQUITY"]
    rows = [",".join(FIELDS)]
    prices = [(100 + 2 * i, 101 + 2 * i) for i in range(300)]
    if repeated:
        prices[81:121] = [(a * 2, b * 2) for a, b in prices[10:50]]
    if decline:
        prices[163:203] = [(700 - i * 10, 695 - i * 10) for i in range(40)]
    for i, (op, close) in enumerate(prices[:n]):
        day = date(2020, 1, 1) + timedelta(days=i)
        rows.append(
            f"{profile.market},{profile.instrument},{profile.currency},{day},{day}T01:00:00Z,{day}T07:00:00Z,{op},{close},10000000,1,1,1,unbounded,,"
        )
    raw = ("\n".join(rows) + "\n").encode()
    return parse_market(raw, profile)


def config(market):
    return Config(initial_cash="1000000", fee_fixed=market.profile.fixed_fee, fee_bps="0", slippage_bps="0")


def advance_at(db, market, monkeypatch):
    # Freeze in the declared gap before the next simulated evaluation.
    SimulatedClock.instant = datetime.fromisoformat(market.sessions[-1][1]) + timedelta(hours=1)
    monkeypatch.setattr(ej, "datetime", SimulatedClock)
    return ej.advance(db, market, config(market))


def test_retrospective_legacy_adoption_is_not_promotion_evidence(tmp_path):
    db = tmp_path / "journal.sqlite"
    first = market_at(80)
    ej.advance(db, first, config(first))
    matured = market_at(121)
    legacy = ej.advance(db, matured, config(matured))
    assert legacy["folds"][0]["decision"] == "adopt_research_challenger"
    assert legacy["research_incumbent"] is not None
    assert legacy["folds"][0]["sessions_after_freeze_clock"] is False
    before = db.read_bytes()
    fresh = review(db, matured)
    assert fresh["status"] == "unconfirmed" and fresh["confirmed_research_spec"] is None
    assert fresh["events"][0]["reasons"] == ["retrospective_or_open_before_frozen_clock"]
    assert fresh["events"][0]["checks"] == []
    assert verify(db, matured, fresh) and before == db.read_bytes()


def test_two_exact_events_then_rollback_in_simulated_host_clock(tmp_path, monkeypatch):
    db = tmp_path / "journal.sqlite"
    advance_at(db, market_at(80, decline=True), monkeypatch)
    m1 = market_at(121, decline=True)
    advance_at(db, m1, monkeypatch)
    first = review(db, m1)
    assert first["events"][0]["admissible"]
    assert first["events"][0]["decision"] == "new_candidate_needs_second_event"
    assert first["pending_review_candidate"] is not None and first["confirmed_research_spec"] is None
    # Duplicate reading or reimport of the same archive does not create an event.
    assert review(db, m1) == first
    advance_at(db, m1, monkeypatch)
    assert review(db, m1) == first
    # More data than the pending test is not counted until the legacy journal
    # actually resolves the committed event; do not infer from raw suffix.
    m2 = market_at(162, decline=True)
    stale = review(db, m2)
    assert stale["status"] == "awaiting_mature_journal_resolution" and stale["event_count"] == 1
    assert stale["events"][0] == first["events"][0]
    advance_at(db, m2, monkeypatch)
    second = review(db, m2)
    assert second["status"] == "simulated_research_confirmed"
    assert second["confirmed_research_spec"] == first["pending_review_candidate"]["spec"]
    assert second["events"][1]["confirmed_from"] == [e["evaluation_sha256"] for e in second["events"]]
    assert not second["live_eligibility"] and not second["clock_provenance_verified"]
    m3 = market_at(203, decline=True)
    advance_at(db, m3, monkeypatch)
    third = review(db, m3)
    assert third["events"][2]["admissible"]
    assert third["events"][2]["decision"] == "rollback_research_candidate"
    assert third["confirmed_research_spec"] is None and not third["automatic_deployment"]
    assert third["events"][:2] == second["events"]


def test_repeated_scaled_training_path_cannot_be_a_confirmation(tmp_path, monkeypatch):
    db = tmp_path / "journal.sqlite"
    advance_at(db, market_at(80, repeated=True), monkeypatch)
    matured = market_at(121, repeated=True)
    legacy = advance_at(db, matured, monkeypatch)
    assert legacy["folds"][0]["sessions_after_freeze_clock"] is True
    assert legacy["folds"][0]["decision"] == "adopt_research_challenger"
    report = review(db, matured)
    [event] = report["events"]
    assert event["reasons"] == ["prior_price_path_reused"]
    assert event["duplicate_witness"]["prior_start_index"] == 10
    assert event["duplicate_witness"]["evaluation_start_index"] == 81
    assert report["pending_review_candidate"] is None and report["confirmed_research_spec"] is None


def test_self_report_tampering_and_redated_freeze_refused(tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "journal.sqlite"
    advance_at(db, market_at(80), monkeypatch)
    m = market_at(121)
    advance_at(db, m, monkeypatch)
    # Receipt self-hash alone is not evidence; complete replay must agree.
    with sqlite3.connect(db) as con:
        state = json.loads(con.execute("SELECT payload FROM evolution").fetchone()[0])
        state["history"][0]["evaluation"]["challenger_metrics"]["base"]["net_return"] = "999"
        event = state["history"][0]["evaluation"]
        event["sha256"] = ej._stamp({k: v for k, v in event.items() if k != "sha256"})["sha256"]
        con.execute("UPDATE evolution SET payload=?", (encoded(state),))
    with pytest.raises(ValueError, match="does not reproduce"):
        review(db, m)


def test_freeze_clock_before_training_close_is_refused(tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "journal.sqlite"
    m = market_at(80)
    advance_at(db, m, monkeypatch)
    with sqlite3.connect(db) as con:
        state = json.loads(con.execute("SELECT payload FROM evolution").fetchone()[0])
        f = state["pending"]
        f["frozen_at"] = "2019-12-31T23:59:59Z"
        f["sha256"] = ej._stamp({k: v for k, v in f.items() if k != "sha256"})["sha256"]
        con.execute("UPDATE evolution SET payload=?", (encoded(state),))
    with pytest.raises(ValueError, match="frozen clock"):
        review(db, m)


def test_cli_readonly_and_recompute(tmp_path):
    db = tmp_path / "journal.sqlite"
    m = market_at(80)
    ej.advance(db, m, config(m))
    csv, profile, report = (tmp_path / name for name in ("market.csv", "profile.json", "review.json"))
    csv.write_bytes(m.snapshot.raw)
    profile.write_bytes(encoded(m.profile.__dict__))
    before = Path(db).read_bytes()
    args = ["--journal", str(db), "--csv", str(csv), "--profile", str(profile)]
    assert main(["review", *args, "--out", str(report)]) == 0
    assert main(["verify", *args, str(report)]) == 0
    assert main(["review", *args, "--out", str(report)]) == 2
    assert before == db.read_bytes()
    payload = json.loads(report.read_bytes())
    payload["event_count"] = 1
    report.write_bytes(encoded(payload))
    assert main(["verify", *args, str(report)]) == 2


def test_original_archive_provenance_must_reproduce_and_training_capture_precede_freeze(tmp_path, monkeypatch):
    import sqlite3

    from test_archive_learning import fixture

    from evoquant.archive_learning import convert

    archive, profile, sessions = fixture(tmp_path, 84)
    journal = tmp_path / "journal.sqlite"
    first, r1 = convert(archive.path, sessions[:61], sessions[60] + "T09:00:00Z", profile)
    monkeypatch.setattr(ej, "datetime", SimulatedClock)
    # Deliberately claim a freeze at 08:00, before its 08:30 declared capture;
    # it is after session close, so legacy local replay alone cannot detect it.
    SimulatedClock.instant = datetime.fromisoformat(sessions[60] + "T08:00:00Z")
    ej.advance(journal, first, config(first), train=60, test=22, gap=1, archive_receipt=r1)
    cutoff = sessions[-1] + "T09:00:00Z"
    grown, receipt = convert(archive.path, sessions, cutoff, profile)
    SimulatedClock.instant = datetime.fromisoformat(cutoff)
    ej.advance(journal, grown, config(grown), train=60, test=22, gap=1, archive_receipt=receipt)
    unchecked = review(journal, grown)
    assert unchecked["archive_capture_provenance_reproduced"] is False
    assert "archive_capture_provenance_not_reproduced" in unchecked["events"][0]["reasons"]
    before = archive.path.read_bytes(), journal.read_bytes()
    checked = review(journal, grown, archive=archive.path, archive_as_of=cutoff)
    assert checked["archive_capture_provenance_reproduced"] is True
    assert checked["archive_receipt_sha256"] == receipt["receipt_sha256"]
    assert "training_capture_after_frozen_clock" in checked["events"][0]["reasons"]
    assert "archive_capture_provenance_not_reproduced" not in checked["events"][0]["reasons"]
    assert not checked["source_vintage_verified"]
    assert before == (archive.path.read_bytes(), journal.read_bytes())
    with sqlite3.connect(journal) as con:
        state = json.loads(con.execute("SELECT payload FROM evolution").fetchone()[0])
        state["archive_captures"][0]["capture_sha256"] = "f" * 64
        con.execute("UPDATE evolution SET payload=?", (encoded(state),))
    with pytest.raises(ValueError, match="capture provenance differs"):
        review(journal, grown, archive=archive.path, archive_as_of=cutoff)


def test_desktop_promotion_review_is_read_only_and_replayable(tmp_path):
    from dataclasses import asdict

    from evoquant.studio2 import Studio2

    db = tmp_path / "journal.sqlite"
    first, matured = market_at(80), market_at(121)
    ej.advance(db, first, config(first))
    ej.advance(db, matured, config(matured))
    original = db.read_bytes()
    csv, profile = tmp_path / "market.csv", tmp_path / "profile.json"
    csv.write_bytes(matured.snapshot.raw)
    profile.write_bytes(encoded(asdict(matured.profile)))
    app = Studio2(tmp_path / "workspace")
    sources = {"journal": db, "csv": csv, "profile": profile}
    assert not app.run_action("promotion-review", {k: str(p) for k, p in sources.items()})["ok"]
    tokens = {k: app._tools._register_selection("promotion-review", k, p)["token"] for k, p in sources.items()}
    d = app.run_action("promotion-review", tokens)
    assert d["ok"], d
    data = d["result"]["data"]
    assert data["研究状态"] == "unconfirmed" and not data["自动部署"] and not data["实盘资格"]
    assert original == db.read_bytes()
    artifact = tmp_path / "workspace" / "studio2-managed" / data["path"]
    token = app._tools._register_selection("promotion-review", "review_report", artifact)["token"]
    assert app.run_action("promotion-review", {**tokens, "review_report": token})["result"]["data"]["verified"]
    assert original == db.read_bytes()
