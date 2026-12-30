"""Read-only, two-event research qualification over replayed learning journals.

This additive review does not change legacy evolution decisions or activate a
strategy. Local timestamps and declared source data are not external evidence.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .engine import Config
from .evolution_journal import MAX_GENERATIONS, _archive_binding, _freeze, _resolve, _stamp
from .evolution_journal import SCHEMA as JOURNAL_SCHEMA
from .external_evidence_audit import WINDOW, _window_hashes
from .market import load_market, load_profile, parse_market
from .report import digest, encoded
from .strategy_dsl import ExpressionStrategy
from .strategy_evolution import _eligible, _evaluate, _improves, _segment
from .strategy_research import REPORT_LIMIT, _identity, read_object, write_report

SCHEMA = "evoquant.promotion-review/1"
MAX_DB = 256 << 20
MAX_STATE = 100 << 20
CONFIRMATIONS = 2


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate learning state JSON field")
        obj[key] = value
    return obj


def _clock(stamp):
    if type(stamp) is not str or len(stamp) != 20 or not stamp.endswith("Z"):
        raise ValueError("invalid frozen UTC clock")
    dt = datetime.fromisoformat(stamp)
    if dt.strftime("%Y-%m-%dT%H:%M:%SZ") != stamp:
        raise ValueError("invalid frozen UTC clock")
    return dt


def _scope(market):
    return encoded([market.profile.market, market.profile.instrument, market.profile.currency]).decode()


def _read_state(path, scope):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DB:
        raise ValueError("bounded regular local learning database required")
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("close learning writer and checkpoint before review")
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15, isolation_level=None)
    ) as con:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("BEGIN")
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='evolution' AND type='table'").fetchone():
            raise ValueError("not a learning journal")
        row = con.execute(
            "SELECT CASE WHEN length(payload)<=? THEN payload END FROM evolution WHERE scope=?", (MAX_STATE, scope)
        ).fetchone()
        if not row or type(row[0]) is not bytes:
            raise ValueError("missing or oversized learning state for requested market scope")
        state = json.loads(row[0], object_pairs_hook=_unique)
        con.commit()
    return state


def _same(a, b):
    # Compare canonical bytes, rather than Python's bool/int equality.
    return encoded(a) == encoded(b)


def _candidate_key(spec):
    return ExpressionStrategy.from_spec(spec).compiled().identity if spec is not None else None


def _validated_history(state, market, now):
    """Independently replay every frozen and resolved legacy record (including pending)."""
    if type(state) is not dict or set(state) not in (
        {"identity", "history", "pending"},
        {"identity", "history", "pending", "archive_captures"},
    ):
        raise ValueError("invalid learning state shape")
    identity = state["identity"]
    config = Config(**identity["config"])
    _identity(market.snapshot, config, "market_profile", market)
    plan = identity["plan"]
    if type(plan) is not dict or set(plan) != {"train", "test", "gap"}:
        raise ValueError("invalid learning plan")
    train, test, gap = (plan[k] for k in ("train", "test", "gap"))
    if any(type(x) is not int for x in (train, test, gap)) or not (
        60 <= train <= 240 and 22 <= test <= 120 and 1 <= gap <= 30
    ):
        raise ValueError("invalid bounded learning plan")
    archive = "archive_contract" in identity
    if archive != ("archive_captures" in state):
        raise ValueError("learning archive binding differs")
    provenance = {}
    if archive:
        # The CSV reproduces price and execution inputs, not the original
        # capture database. We deliberately do not give archive-bound events
        # stronger qualifications from receipt assertions alone.
        contract = identity["archive_contract"]
        if (
            type(contract) is not dict
            or set(contract) != {"schema", "symbol", "dataset_kind", "source", "roster_source", "anchor"}
            or contract["schema"] != "evoquant.archive-learning-input/1"
            or contract["symbol"] != market.profile.instrument
            or contract["source"] != market.profile.data_source
        ):
            raise ValueError("invalid archive contract")
        provenance = {"archive_contract": contract}
    expected = _stamp(
        {
            "schema": JOURNAL_SCHEMA,
            "engine": ENGINE_CONTRACT_VERSION,
            "profile_sha256": market.profile_sha256,
            "profile_source_kind": market.profile.source_kind,
            "config": asdict(config),
            "plan": plan,
            "scope": _scope(market),
            **provenance,
        }
    )
    if not _same(identity, expected):
        raise ValueError("learning identity differs from exact market, rules or plan")
    n = len(market.snapshot.bars)
    if n < train or _clock(market.sessions[-1][1]) > now:
        raise ValueError("insufficient or not-yet-closed market observations")
    history, pending = state["history"], state["pending"]
    if type(history) is not list or len(history) > MAX_GENERATIONS:
        raise ValueError("invalid learning history length")
    if (pending is None) != (len(history) == MAX_GENERATIONS):
        raise ValueError("missing pending generation or exceeded generation limit")
    previous, prior, incumbent, last_stop = identity["sha256"], None, None, 0
    last_clock = None
    events = []

    def freeze(record):
        cutoff = record["cutoff_count"]
        if type(cutoff) is not int or not max(train, last_stop) <= cutoff <= n:
            raise ValueError("learning cutoff out of range or reuses committed evaluation")
        stamp = _clock(record["frozen_at"])
        if not _clock(market.sessions[cutoff - 1][1]) <= stamp <= now or (
            last_clock is not None and stamp < last_clock
        ):
            raise ValueError("frozen clock before training close, future or regressed")
        regenerated = _freeze(market, config, plan, cutoff, previous, prior, incumbent, record["frozen_at"])
        if not _same(regenerated, record):
            raise ValueError("frozen training record does not reproduce")
        return cutoff, stamp, regenerated

    for pair in history:
        if type(pair) is not dict or set(pair) != {"frozen", "evaluation"}:
            raise ValueError("invalid generation pair")
        cutoff, stamp, frozen = freeze(pair["frozen"])
        start, stop = cutoff + gap, cutoff + gap + test
        if stop > n:
            raise ValueError("evaluation extends beyond supplied market data")
        evaluated = _resolve(market, config, plan, frozen)
        if not _same(evaluated, pair["evaluation"]):
            raise ValueError("evaluated generation does not reproduce")
        events.append((frozen, evaluated, start, stop, stamp))
        previous, prior, incumbent = evaluated["sha256"], frozen["training"], evaluated["incumbent_after"]
        last_stop, last_clock = stop, stamp
    pending_due = False
    if pending is not None:
        cutoff, _, _ = freeze(pending)
        pending_due = n >= cutoff + gap + test
    return config, events, pending_due, archive


def _admissible(market, config, frozen, evaluation, start, stop, event, confirmed, pending):
    segment = _segment(market.snapshot, market, start, stop)
    controls = evaluation["evaluation_controls"]
    measured = {}

    def assess(spec):
        identity = _candidate_key(spec)
        if identity not in measured:
            metrics = _evaluate(segment, config, spec)
            measured[identity] = metrics
            event["checks"].append(
                {"candidate": identity, "metrics": metrics, "eligible": _eligible(metrics, controls)}
            )
        return measured[identity]

    old_metrics = assess(confirmed) if confirmed is not None else None
    rolled_back = old_metrics is not None and not _eligible(old_metrics, controls)
    if rolled_back:
        confirmed = pending = None
        old_metrics = None

    def qualifying(spec):
        if spec is None or _candidate_key(spec) == _candidate_key(confirmed):
            return False
        metrics = assess(spec)
        return _eligible(metrics, controls) and (old_metrics is None or _improves(metrics, old_metrics))

    if pending is not None and qualifying(pending["spec"]):
        # Its identity was frozen in an earlier distinct event. Even
        # if the new training winner changes, no holdout is used to
        # generate the previously fixed candidate under review.
        confirmed = pending["spec"]
        event["confirmed_from"] = [pending["first_evaluation"], evaluation["sha256"]]
        pending = None
        event["decision"] = "confirm_research_candidate"
    else:
        pending = None
        if qualifying(frozen["challenger"]):
            pending = {"spec": frozen["challenger"], "first_evaluation": evaluation["sha256"]}
        event["decision"] = (
            "rollback_research_candidate"
            if rolled_back
            else "new_candidate_needs_second_event"
            if pending
            else "retain_research_candidate"
            if confirmed
            else "unconfirmed"
        )

    return confirmed, pending


def _qualify(market, config, events, archive, capture_stamps):
    # Hash every fixed 22-bar window once. For each event, compare only its
    # internal windows against fully earlier windows; no future access can
    # establish or disqualify an earlier event.
    observed = replace(market.snapshot, bars=market.snapshot.bars[: events[-1][3]]) if events else None
    windows = list(_window_hashes(observed)) if observed else []
    before = {}
    indexed = 0
    confirmed = None
    pending = None
    reviewed = []
    for frozen, evaluation, start, stop, stamp in events:
        while indexed + WINDOW <= start:
            before.setdefault(windows[indexed], indexed)
            indexed += 1
        duplicate = next((i for i in range(start, stop - WINDOW + 1) if windows[i] in before), None)
        witness = None
        if duplicate is not None:
            witness = {
                "prior_start_index": before[windows[duplicate]],
                "evaluation_start_index": duplicate,
                "window_observations": WINDOW,
                "window_sha256": windows[duplicate],
            }
        event = {
            "frozen_sha256": frozen["sha256"],
            "evaluation_sha256": evaluation["sha256"],
            "start_index": start,
            "stop_index_exclusive": stop,
            "first": evaluation["evaluate_from"],
            "last": evaluation["evaluate_through"],
            "duplicate_witness": witness,
            "legacy_decision": evaluation["decision"],
            "checks": [],
        }
        reasons = []
        if _clock(market.sessions[start][0]) <= stamp:
            reasons.append("retrospective_or_open_before_frozen_clock")
        if witness is not None:
            reasons.append("prior_price_path_reused")
        if archive and capture_stamps is None:
            reasons.append("archive_capture_provenance_not_reproduced")
        if capture_stamps is not None and max(capture_stamps[: frozen["cutoff_count"] + 1]) > stamp:
            reasons.append("training_capture_after_frozen_clock")
        event["admissible"] = not reasons
        event["reasons"] = reasons
        if reasons:
            confirmed = pending = None
            event["decision"] = "reset_to_unconfirmed_evidence"
        else:
            confirmed, pending = _admissible(market, config, frozen, evaluation, start, stop, event, confirmed, pending)
        event["confirmed_after"] = _candidate_key(confirmed)
        event["pending_after"] = _candidate_key(pending["spec"]) if pending else None
        reviewed.append(event)
    return confirmed, pending, reviewed


def _verify_archive(state, market, archive, archive_as_of, archive_bound):
    if archive is None and archive_as_of is None:
        return None, None
    if not archive_bound or archive is None or archive_as_of is None:
        raise ValueError("archive-bound review requires actual archive and explicit archive as_of together")
    from .archive_learning import convert

    _clock(archive_as_of)
    contract = state["identity"]["archive_contract"]
    sessions = [contract["anchor"], *(str(b.day) for b in market.snapshot.bars)]
    replayed, receipt = convert(archive, sessions, archive_as_of, market.profile)
    if replayed != market:
        raise ValueError("actual archive does not reproduce exact market CSV and rules")
    binding, captures = _archive_binding(replayed, receipt)
    prior = state["archive_captures"]
    cutoffs = [row["evaluation"]["prefix_count"] for row in state["history"]]
    if state["pending"] is not None:
        cutoffs.append(state["pending"]["cutoff_count"])
    if (
        binding != contract
        or type(prior) is not list
        or not max(cutoffs) + 1 <= len(prior) <= len(captures)
        or not _same(prior, captures[: len(prior)])
    ):
        raise ValueError("actual capture provenance differs from committed archive prefix")
    return [_clock(c["captured_at"]) for c in captures], receipt["receipt_sha256"]


def review(path: Path, market, *, archive: Path | None = None, archive_as_of: str | None = None) -> dict:
    # Reparse caller bytes; no supplied object fields or reports replace replay.
    if parse_market(market.snapshot.raw, market.profile) != market:
        raise ValueError("market object does not match exact parsed bytes and rules")
    state = _read_state(path, _scope(market))
    config, events, pending_due, archive_bound = _validated_history(state, market, datetime.now(UTC))
    capture_stamps, archive_receipt = _verify_archive(state, market, archive, archive_as_of, archive_bound)
    confirmed, pending, reviewed = _qualify(market, config, events, archive_bound, capture_stamps)
    stale_limit = state["pending"] is None and len(market.snapshot.bars) > events[-1][3]
    withheld = pending_due or stale_limit
    result = {
        "schema": SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "market_data_sha256": market.data_sha256,
        "profile_sha256": market.profile_sha256,
        "journal_state_sha256": digest(encoded(state)),
        "source_kind": market.profile.source_kind,
        "required_distinct_events": CONFIRMATIONS,
        "event_count": len(reviewed),
        "events": reviewed,
        "pending_review_candidate": pending if not withheld else None,
        "confirmed_research_spec": confirmed if not withheld else None,
        "status": (
            "awaiting_mature_journal_resolution"
            if pending_due
            else "bounded_generation_limit_review_stale"
            if stale_limit
            else (
                "simulated_research_confirmed"
                if market.profile.source_kind == "synthetic"
                else "locally_research_confirmed"
            )
            if confirmed
            else "unconfirmed"
        ),
        "clock_provenance_verified": False,
        "source_vintage_verified": False,
        "archive_capture_provenance_reproduced": capture_stamps is not None if archive_bound else None,
        "archive_receipt_sha256": archive_receipt,
        "statistical_independence_verified": False,
        "live_eligibility": False,
        "automatic_deployment": False,
        "model_calls": 0,
        "warning": "Two-event local retrospective replay and declared freeze-clock check, not a trusted external clock or source proof. Synthetic fixtures only demonstrate mechanics. No journal, order, account or strategy changes. Duplicate check covers exact proportional 22-observation windows only; separate hypotheses and future independent validation still required.",
    }
    result["review_sha256"] = digest(encoded(result))
    return result


def verify(path: Path, market, report: dict, *, archive: Path | None = None, archive_as_of: str | None = None) -> bool:
    try:
        return _same(review(path, market, archive=archive, archive_as_of=archive_as_of), report)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ArithmeticError,
        OSError,
        sqlite3.Error,
        RecursionError,
    ):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for command in ("review", "verify"):
        action = actions.add_parser(command)
        action.add_argument("--journal", type=Path, required=True)
        action.add_argument("--csv", type=Path, required=True)
        action.add_argument("--profile", type=Path, required=True)
        action.add_argument("--archive", type=Path)
        action.add_argument("--archive-as-of")
        if command == "review":
            action.add_argument("--out", type=Path, required=True)
        else:
            action.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.csv.is_symlink() or not args.csv.is_file():
            raise ValueError("market CSV must be regular local file")
        market = load_market(args.csv, load_profile(args.profile))
        if args.action == "verify":
            if not verify(
                args.journal,
                market,
                read_object(args.report, REPORT_LIMIT),
                archive=args.archive,
                archive_as_of=args.archive_as_of,
            ):
                raise ValueError("promotion review differs on recomputation")
            print("verified")
        else:
            write_report(args.out, review(args.journal, market, archive=args.archive, archive_as_of=args.archive_as_of))
            print(args.out)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ArithmeticError,
        OSError,
        sqlite3.Error,
        RecursionError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
