"""Optional CGK 1.2.0 opaque training-gate component diagnostics; no strategy promotion."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .cgk_compat import require_supported
from .data import synthetic
from .factor_family import FAMILY_SCHEMA, MAX_TOTAL_CANDIDATES
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object, verify_expression

SCHEMA = "evoquant.factor-gate-diagnostics/1"
SAMPLE_SCHEMA = "evoquant.factor-gate-sample/1"
GOAL = "factor-training-gate-components"
PROJECT_PREFIX = "evoquant:factor-gate:"
FACT_SUBJECT = "factor_training"
FACT_RELATION = "gate_evidence_sha256"
FACT_SOURCE = "replayed-synthetic-training"
SCENARIOS = ("base", "double_cost")
COMPONENTS = (
    ("nonzero_fills", "no_fills"),
    ("not_risk_stopped", "risk_stopped"),
    ("nonnegative_net_return", "negative_net_return"),
)
PROBLEMS = dict(COMPONENTS)
MAX_BUDGET = 128
MAX_SCOPES = 64
MAX_CASES_PER_SCOPE = MAX_TOTAL_CANDIDATES * len(SCENARIOS) * len(COMPONENTS)
JOURNAL_LIMIT = 64 * 1024 * 1024
APPLICATION_ID = 0x45564744
HEX = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class DiagnosticContract:
    schema: str = SCHEMA
    sample_schema: str = SAMPLE_SCHEMA
    goal: str = GOAL
    project_prefix: str = PROJECT_PREFIX
    fact_source: str = FACT_SOURCE
    strategy_prefix: str = "factor-gate-v1:"
    application_id: int = APPLICATION_ID
    max_cases: int = MAX_CASES_PER_SCOPE
    source: str = "exact_builtin_synthetic"


LEGACY = DiagnosticContract()


def _hash(value):
    return digest(encoded(value))


def _hex(value):
    return type(value) is str and HEX.fullmatch(value) is not None


@dataclass(frozen=True)
class Case:
    scope: str
    candidate: str
    scenario: str
    component: str
    passed: bool
    contract: DiagnosticContract = LEGACY

    @property
    def sample(self):
        return _hash(
            {
                "schema": self.contract.sample_schema,
                "scope_sha256": self.scope,
                "candidate_sha256": self.candidate,
                "scenario": self.scenario,
                "component": self.component,
            }
        )

    @property
    def strategy(self):
        return self.contract.strategy_prefix + self.component

    @property
    def problem(self):
        return None if self.passed else PROBLEMS[self.component]

    @property
    def attempt(self):
        return (self.contract.project_prefix + self.scope, self.contract.goal, self.sample, self.strategy, self.problem)

    def descriptor(self):
        return {
            "sample_id": self.sample,
            "candidate_sha256": self.candidate,
            "scenario": self.scenario,
            "component": self.component,
            "passed": self.passed,
            "problem": self.problem,
        }


@dataclass(frozen=True)
class Scope:
    identity: str
    evidence: str
    cases: tuple[Case, ...]

    @property
    def manifest(self):
        return _hash([case.descriptor() for case in self.cases])

    @property
    def metadata(self):
        return (self.identity, self.evidence, self.manifest, len(self.cases))


def _scopes(snapshot, report, market):
    # Compare complete Snapshot objects, not just raw bytes: caller cannot
    # substitute altered/private bars with the synthetic raw digest.
    if snapshot != synthetic() or market is not None or type(report) is not dict:
        raise ValueError("gate diagnostics require the exact built-in synthetic snapshot, without market profile")
    if report.get("source") != "synthetic" or report.get("schema") != FAMILY_SCHEMA:
        raise ValueError("gate diagnostics require a synthetic factor-family study report")
    try:
        verified = verify_expression(snapshot, report)
    except (ValueError, KeyError, TypeError, ArithmeticError, RecursionError) as exc:
        raise ValueError("factor family report must reproduce before diagnostics") from exc
    if not verified:
        raise ValueError("factor family report must reproduce before diagnostics")
    # Full report is replayed by host above. Only frozen training gate components
    # (not prices, metrics, holdout values, strategy text or selections) enter cases.
    scopes = []
    for fold in report["folds"]:
        scope, evidence = fold["training_scope_sha256"], fold["training_evidence_sha256"]
        if not _hex(scope) or not _hex(evidence) or any(s.identity == scope for s in scopes):
            raise ValueError("invalid or duplicate training scope identity")
        cases = []
        seen = set()
        for trial in sorted(fold["training_trials"], key=lambda t: t["candidate"]):
            candidate = trial["candidate"]
            if not _hex(candidate) or candidate in seen:
                raise ValueError("invalid or duplicate candidate identity")
            seen.add(candidate)
            checks = []
            for scenario in SCENARIOS:
                metrics = trial[scenario]
                bits = (metrics["fills"] > 0, not metrics["risk_stopped"], Decimal(metrics["net_return"]) >= 0)
                for (component, _), passed in zip(COMPONENTS, bits, strict=True):
                    checks.append(passed)
                    cases.append(Case(scope, candidate, scenario, component, passed))
            if trial["eligible"] != all(checks):
                raise ValueError("component gates diverge from frozen eligibility")
        if not 1 <= len(cases) <= MAX_CASES_PER_SCOPE:
            raise ValueError("scope gate case limit exceeded")
        scopes.append(Scope(scope, evidence, tuple(cases)))
    if not 2 <= len(scopes) <= 8:
        raise ValueError("invalid bounded training scope count")
    return tuple(scopes)


def _runtime():
    try:
        from agh_cgk import __version__ as version
        from agh_cgk.tasks import Fact, Task, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime required; install the pinned .[cgk] extra") from exc
    require_supported(version)
    return version, Fact, Task, TaskLedger


def _connect(path, *, read_only=False, check=True, contract=LEGACY):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > JOURNAL_LIMIT:
        raise ValueError("diagnostic journal must be an existing bounded local regular SQLite file")
    db = sqlite3.connect(
        path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rw"), uri=True, timeout=30, isolation_level=None
    )
    try:
        if check and (
            db.execute("PRAGMA application_id").fetchone()[0] != contract.application_id
            or db.execute("PRAGMA user_version").fetchone()[0] != 1
        ):
            raise ValueError("expected dedicated factor gate diagnostic journal; legacy factor ledger not accepted")
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def _transaction(path, *, read_only=False, contract=LEGACY):
    with closing(_connect(path, read_only=read_only, contract=contract)) as db:
        db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def _initialize(path, TaskLedger, contract=LEGACY):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    initialized = False
    try:
        # Use the actual CGK schema initializer, with no facts/attempts created.
        TaskLedger(path).recall(contract.project_prefix + "initialize", FACT_SUBJECT, FACT_RELATION, as_of=0)
        with closing(_connect(path, check=False, contract=contract)) as db:
            db.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE gate_scopes(
                    scope TEXT PRIMARY KEY, evidence TEXT NOT NULL, manifest TEXT NOT NULL,
                    expected_count INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','ready')));
                CREATE TABLE gate_receipts(
                    scope TEXT NOT NULL, sample TEXT PRIMARY KEY, candidate TEXT NOT NULL,
                    scenario TEXT NOT NULL, component TEXT NOT NULL, passed INTEGER NOT NULL CHECK(passed IN (0,1)),
                    state TEXT NOT NULL CHECK(state IN ('pending','complete')));
                """
            )
            db.execute(f"PRAGMA application_id={contract.application_id}")
            db.execute("PRAGMA user_version=1")
            db.execute("COMMIT")
        initialized = True
    finally:
        if not initialized:
            path.unlink(missing_ok=True)


def _fact_row(scope, evidence, contract=LEGACY):
    return (contract.project_prefix + scope, FACT_SUBJECT, FACT_RELATION, evidence, contract.fact_source, 0)


def _state(db, current, contract=LEGACY):
    """Check host markers and CGK records, including deletion or conflicting receipts."""
    scope_rows = db.execute("SELECT scope,evidence,manifest,expected_count,state FROM gate_scopes").fetchall()
    if len(scope_rows) > MAX_SCOPES:
        raise ValueError("diagnostic journal scope bound exceeded")
    stores = {r[0]: r for r in scope_rows}
    current = {scope.identity: scope for scope in current}
    expected = {scope.identity: {case.sample: case for case in scope.cases} for scope in current.values()}
    for key, row in stores.items():
        if (
            not all(_hex(v) for v in row[:3])
            or not 1 <= row[3] <= contract.max_cases
            or row[4] not in ("pending", "ready")
        ):
            raise ValueError("invalid diagnostic scope marker")
        if key in current and row[:4] != current[key].metadata:
            raise ValueError("diagnostic scope conflicts with frozen training evidence")
    facts = db.execute("SELECT project,subject,relation,value,source,at FROM facts").fetchall()
    allowed_facts = {_fact_row(scope, row[1], contract) for scope, row in stores.items()}
    if len(facts) != len(set(facts)) or any(row not in allowed_facts for row in facts):
        raise ValueError("unexpected or conflicting CGK diagnostic fact")
    for scope, row in stores.items():
        if row[4] == "ready" and _fact_row(scope, row[1], contract) not in facts:
            raise ValueError("missing committed CGK diagnostic fact")
    receipts = db.execute("SELECT scope,sample,candidate,scenario,component,passed,state FROM gate_receipts").fetchall()
    if len(receipts) > MAX_SCOPES * contract.max_cases:
        raise ValueError("diagnostic journal receipt bound exceeded")
    attempts = db.execute("SELECT project,goal,sample,strategy,problem FROM attempts").fetchall()
    actual = {r[2]: r for r in attempts}
    if len(actual) != len(attempts) or len(attempts) > len(receipts):
        raise ValueError("unexpected or duplicate CGK diagnostic attempt")
    markers = {}
    counts = Counter()
    for scope, sample, candidate, scenario, component, passed, state in receipts:
        if (
            scope not in stores
            or stores[scope][4] != "ready"
            or not _hex(candidate)
            or scenario not in SCENARIOS
            or component not in PROBLEMS
            or passed not in (0, 1)
            or state not in ("pending", "complete")
        ):
            raise ValueError("invalid diagnostic receipt marker")
        case = Case(scope, candidate, scenario, component, bool(passed), contract)
        if sample != case.sample or (scope in expected and expected[scope].get(sample) != case):
            raise ValueError("stored diagnostic receipt differs from replay")
        if sample in actual and actual[sample] != case.attempt:
            raise ValueError("stored CGK reason or sample differs from replay")
        if state == "complete" and sample not in actual:
            raise ValueError("committed CGK diagnostic receipt missing")
        markers[sample] = (case, state)
        counts[scope] += 1
        if counts[scope] > stores[scope][3]:
            raise ValueError("too many diagnostic receipts in scope")
    if set(actual) - set(markers):
        raise ValueError("CGK attempt lacks diagnostic reservation")
    for table in ("recovery_cases", "trials", "monitoring", "policy_costs", "statements", "executions"):
        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError("unrelated CGK activity in dedicated diagnostic journal")
    return stores, markers, actual


def _ensure_scope(path, scope, ledger, Fact, contract=LEGACY):
    fact = _fact_row(scope.identity, scope.evidence, contract)
    with _transaction(path, contract=contract) as db:
        old = db.execute(
            "SELECT scope,evidence,manifest,expected_count,state FROM gate_scopes WHERE scope=?", (scope.identity,)
        ).fetchone()
        if old is None:
            if db.execute("SELECT COUNT(*) FROM gate_scopes").fetchone()[0] >= MAX_SCOPES:
                raise ValueError("diagnostic journal scope limit reached")
            db.execute("INSERT INTO gate_scopes VALUES(?,?,?,?,'pending')", scope.metadata)
        elif old[:4] != scope.metadata:
            raise ValueError("diagnostic scope conflicts with frozen training")
        matches = db.execute(
            "SELECT project,subject,relation,value,source,at FROM facts WHERE project=?", (fact[0],)
        ).fetchall()
        if matches and matches != [fact]:
            raise ValueError("CGK fact conflicts with frozen training")
        if old is not None and old[4] == "ready":
            if matches != [fact]:
                raise ValueError("committed CGK fact missing")
            return
    if not matches:
        try:
            ledger.remember(fact[0], Fact(*fact[1:]))
        except sqlite3.IntegrityError:
            # Concurrent exact first writer is allowed; final exact equality is mandatory.
            pass
    with _transaction(path, contract=contract) as db:
        actual = db.execute(
            "SELECT project,subject,relation,value,source,at FROM facts WHERE project=?", (fact[0],)
        ).fetchall()
        if actual != [fact]:
            raise ValueError("CGK fact missing or conflicting after record")
        db.execute("UPDATE gate_scopes SET state='ready' WHERE scope=?", (scope.identity,))


def _record(path, case, ledger, Task, contract=LEGACY):
    metadata = (case.scope, case.sample, case.candidate, case.scenario, case.component, int(case.passed))
    with _transaction(path, contract=contract) as db:
        previous = db.execute(
            "SELECT scope,sample,candidate,scenario,component,passed,state FROM gate_receipts WHERE sample=?",
            (case.sample,),
        ).fetchone()
        if previous is None:
            db.execute("INSERT INTO gate_receipts VALUES(?,?,?,?,?,?,'pending')", metadata)
        elif previous[:6] != metadata:
            raise ValueError("diagnostic sample conflicts with replay")
        attempt = db.execute(
            "SELECT project,goal,sample,strategy,problem FROM attempts WHERE project=? AND goal=? AND sample=?",
            case.attempt[:3],
        ).fetchone()
        if attempt is not None:
            if attempt != case.attempt:
                raise ValueError("CGK training component conflicts with replay")
            if previous is None:
                raise ValueError("CGK attempt lacks prior diagnostic reservation")
            if previous[6] != "complete":
                db.execute("UPDATE gate_receipts SET state='complete' WHERE sample=?", (case.sample,))
            return False
        if previous is not None and previous[6] == "complete":
            raise ValueError("committed CGK training component missing")
    inserted = False
    try:
        ledger.record(Task(*case.attempt[:3]), case.strategy, passed=case.passed, problem=case.problem)
        inserted = True
    except sqlite3.IntegrityError:
        # CGK primary key rejects duplicate insertion. Accept only the exact
        # replayed receipt from a concurrent writer, not a conflicting value.
        pass
    with _transaction(path, contract=contract) as db:
        actual = db.execute(
            "SELECT project,goal,sample,strategy,problem FROM attempts WHERE project=? AND goal=? AND sample=?",
            case.attempt[:3],
        ).fetchone()
        if actual != case.attempt:
            raise ValueError("CGK component failed exact post-record verification")
        db.execute("UPDATE gate_receipts SET state='complete' WHERE sample=?", (case.sample,))
    return inserted


def _summarize(scopes, state, version, new, budget, contract=LEGACY):
    stores, markers, actual = state
    records = []
    all_known_failures, all_recorded_failures = Counter(), Counter()
    for scope in scopes:
        cases = []
        counts = Counter()
        for case in scope.cases:
            mark = markers.get(case.sample)
            status = "not_recorded" if mark is None else mark[1]
            present = case.sample in actual
            cases.append({**case.descriptor(), "state": status, "cgk_receipt_present": present})
            counts[status] += 1
            if case.problem:
                all_known_failures[case.problem] += 1
                if present:
                    all_recorded_failures[case.problem] += 1
        records.append(
            {
                "training_scope_sha256": scope.identity,
                "training_evidence_sha256": scope.evidence,
                "case_manifest_sha256": scope.manifest,
                "scope_fact_ready": scope.identity in stores and stores[scope.identity][4] == "ready",
                "expected_gate_receipts": len(cases),
                "recorded_gate_receipts": sum(c["cgk_receipt_present"] for c in cases),
                "committed_gate_receipts": counts["complete"],
                "pending_gate_receipts": counts["pending"],
                "complete": counts["complete"] == len(cases),
                "cases": cases,
            }
        )
    return {
        "schema": contract.schema,
        "cgk_version": version,
        "source": contract.source,
        "new_gate_receipts": new,
        "remaining_budget": budget - new,
        "known_training_failure_counts": {problem: all_known_failures[problem] for _, problem in COMPONENTS},
        "recorded_training_failure_counts": {problem: all_recorded_failures[problem] for _, problem in COMPONENTS},
        "records": records,
        "complete": all(r["complete"] for r in records),
        "host_verified_full_report": True,
        "heldout_results_ingested": False,
        "selection_modified": False,
        "generalization_verified": False,
        "model_calls": 0,
        "model_tokens": 0,
        "automatic_deployment": False,
        "limitations": [
            "fixed synthetic training-component receipts only; no new model, strategy, insight or generalization inferred"
            if contract == LEGACY
            else "fixed local training-component receipts only; no market authenticity or generalization inferred",
            "host replays full family report, but CGK receives only fixed identifiers, boolean checks and opaque problem labels"
            if contract == LEGACY
            else "host replays frozen training reports; CGK receives only fixed identifiers, aggregate gate booleans and opaque problem labels",
            "complete is receipt coverage for frozen training components, not successful training, learning or market performance",
            "host reservations detect missing/conflicting local records; not authentication against wholesale journal replacement",
        ],
    }


def _diagnose_scopes(scopes, db_path, *, budget=32, contract=LEGACY):
    if type(budget) is not int or not 0 <= budget <= MAX_BUDGET:
        raise ValueError("gate diagnostic budget must be 0..128")
    if not scopes or any(c.contract != contract for scope in scopes for c in scope.cases):
        raise ValueError("unexpected diagnostic contract")
    version, Fact, Task, TaskLedger = _runtime()
    path = Path(db_path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("expected dedicated local diagnostic SQLite path")
    if not path.exists():
        if budget == 0:
            raise ValueError("zero-budget audit requires an existing diagnostic journal")
        _initialize(path, TaskLedger, contract)
    # All preflight and conflict checks before any receipt or fact modification.
    with _transaction(path, read_only=True, contract=contract) as db:
        before = _state(db, scopes, contract)
    new = 0
    if budget:
        ledger = TaskLedger(path)
        for scope in scopes:
            if new >= budget:
                break
            missing = [c for c in scope.cases if before[1].get(c.sample, (None, None))[1] != "complete"]
            if not missing:
                continue
            _ensure_scope(path, scope, ledger, Fact, contract)
            for case in missing:
                if new >= budget:
                    break
                new += int(_record(path, case, ledger, Task, contract))
    with _transaction(path, read_only=True, contract=contract) as db:
        after = _state(db, scopes, contract)
    return _summarize(scopes, after, version, new, budget, contract)


def diagnose_family_training(snapshot, report, db_path, *, budget=32, market=None):
    return _diagnose_scopes(_scopes(snapshot, report, market), db_path, budget=budget)


def main():
    parser = argparse.ArgumentParser(description="Optional synthetic CGK factor gate diagnostics")
    parser.add_argument("--report", type=Path, required=True, help="frozen synthetic factor-family study JSON")
    parser.add_argument("--db", type=Path, required=True, help="dedicated new diagnostic SQLite journal")
    parser.add_argument("--budget", type=int, default=32)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        # Fail before touching journal if an output already exists.
        if args.out is not None and (
            args.out.exists() or args.out.is_symlink() or args.out.resolve() == args.db.resolve()
        ):
            raise ValueError("diagnostic output must be a new independent file")
        report = read_object(args.report, REPORT_LIMIT)
        result = diagnose_family_training(synthetic(), report, args.db, budget=args.budget)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("xb") as stream:
                stream.write(encoded(result))
        print(json.dumps(result, sort_keys=True, ensure_ascii=True))
        return 0
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, sqlite3.Error) as exc:
        parser.exit(2, f"invalid gate diagnostic input/journal: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
