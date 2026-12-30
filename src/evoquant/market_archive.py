"""Append-only local daily market/sector data intake for EvoQuant market-scan.

Accepts normalized authorized vendor exports, never calls a brokerage or
pretends today's constituents were historically available. Missing sessions
cannot be silently filled. No network or provider credentials needed.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from . import market_scan as scan
from .report import digest, encoded

SCHEMA = "evoquant.market-archive/1"
MAX_DAYS = 366
MAX_DAY_BYTES = 4 << 20


def _config(kind, scope, source, roster_source):
    result = {"schema": SCHEMA, "dataset_kind": kind, "scope": scope, "source": source, "roster_source": roster_source}
    # Reuse the scanner's vocabulary and provenance validation.
    scan._config(_manifest(result, ["2000-01-03"], "2000-01-03T10:00:00Z"), min_sessions=1)
    return result


def _manifest(config, sessions, as_of):
    return {"schema": scan.SCHEMA, "as_of": as_of, "sessions": sessions, "scope": config["scope"],
            "dataset_kind": config["dataset_kind"], "source": config["source"], "roster_source": config["roster_source"]}


def _source_evidence(value):
    if value == {"kind": "canonical_csv"}:
        return value
    scan._fields(value, ("kind", "vendor_sha256", "mapping_sha256", "skipped_missing_quotes"))
    if value["kind"] != "vendor_csv" or any(
        type(value[k]) is not str or not re.fullmatch(r"[a-f0-9]{64}", value[k])
        for k in ("vendor_sha256", "mapping_sha256")
    ) or type(value["skipped_missing_quotes"]) is not int or not 0 <= value["skipped_missing_quotes"] <= scan.MAX_SYMBOLS:
        raise ValueError("invalid source evidence contract")
    return value


def _receipt(seq, day, captured_at, roster, bars, evidence, previous):
    return digest(encoded({"schema": SCHEMA, "seq": seq, "session": day, "captured_at": captured_at,
                           "roster_sha256": digest(roster), "bars_sha256": digest(bars), "evidence_sha256": digest(evidence), "previous": previous}))


def _validate_day(config, day, captured_at, roster, bars):
    scan._day(day)
    captured = scan._stamp(captured_at)
    if len(roster) > MAX_DAY_BYTES or len(bars) > MAX_DAY_BYTES:
        raise ValueError("one daily source file exceeds 4 MiB")
    # Reject future observations at capture, including records that will later
    # fail the daily scan's stricter 18:00 cutoff.
    for row in scan._rows(roster, scan.ROSTER):
        if scan._stamp(row[-1]) > captured:
            raise ValueError("roster evidence arrived after capture")
    for row in scan._rows(bars, scan.BARS):
        if scan._stamp(row[-1]) > captured:
            raise ValueError("bar evidence arrived after capture")
    _, members, visible, late = scan._load(_manifest(config, [day], captured_at), roster, bars, min_sessions=1)
    eligible = {s for s, (_, status) in members[day].items()
                if status == "normal" and scan._scope(s, config["scope"])}
    observed = len(eligible & visible[day].keys())
    return {"roster": len(members[day]), "expected": len(eligible), "observed": observed,
            "missing_or_late": len(eligible)-observed, "late_rows": late.get(day, 0)}


class MarketArchive:
    """An existing local SQLite archive. Full hash-chain verification on open/mutation."""

    def __init__(self, path):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("archive must be an existing regular file")

    @classmethod
    def create(cls, path, *, kind, scope, source, roster_source):
        config = _config(kind, scope, source, roster_source)
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("CREATE TABLE archive (id INTEGER PRIMARY KEY CHECK(id=1), "
                             "config BLOB NOT NULL, count INTEGER NOT NULL, head TEXT NOT NULL)")
                conn.execute("CREATE TABLE captures (seq INTEGER PRIMARY KEY, session TEXT UNIQUE NOT NULL, "
                             "captured_at TEXT NOT NULL, roster BLOB NOT NULL, bars BLOB NOT NULL, "
                             "evidence BLOB NOT NULL, previous TEXT NOT NULL, receipt TEXT NOT NULL)")
                payload = encoded(config)
                conn.execute("INSERT INTO archive VALUES (1, ?, 0, ?)", (payload, digest(payload)))
                conn.commit()
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return cls(path)

    @contextmanager
    def _transaction(self, *, write=False):
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("archive path changed")
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True,
                                     timeout=15, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def _load(self, conn, selected=()):
        header = conn.execute("SELECT id, config, count, head FROM archive").fetchall()
        if len(header) != 1 or header[0][0] != 1:
            raise ValueError("missing archive metadata")
        _, payload, expected_count, expected_head = header[0]
        if len(payload) > 65536 or not 0 <= expected_count <= MAX_DAYS:
            raise ValueError("archive bounds exceeded")
        config = json.loads(payload)
        scan._fields(config, ("schema", "dataset_kind", "scope", "source", "roster_source"))
        if encoded(_config(config["dataset_kind"], config["scope"], config["source"], config["roster_source"])) != payload:
            raise ValueError("archive metadata integrity failure")
        head = digest(payload)
        index, captures = {}, {}
        last_day = None
        for seq, day, captured, roster, bars, evidence, previous, receipt in conn.execute(
            "SELECT seq, session, captured_at, roster, bars, evidence, previous, receipt FROM captures ORDER BY seq"
        ):
            if seq != len(index)+1 or seq > expected_count or (last_day is not None and day <= last_day):
                raise ValueError("archive session sequence mismatch")
            scan._day(day)
            scan._stamp(captured)
            if (previous != head or len(roster) > MAX_DAY_BYTES or len(bars) > MAX_DAY_BYTES
                    or len(evidence) > 4096 or receipt != _receipt(seq, day, captured, roster, bars, evidence, previous)):
                raise ValueError("archive capture digest mismatch")
            info = _source_evidence(json.loads(evidence))
            if encoded(info) != evidence:
                raise ValueError("noncanonical source evidence")
            index[day] = {"captured_at": captured, "receipt": receipt, "source_evidence": info}
            if day in selected:
                captures[day] = (roster, bars, evidence)
            head, last_day = receipt, day
        if len(index) != expected_count or head != expected_head:
            raise ValueError("archive head or count mismatch")
        return config, head, index, captures

    def status(self):
        with self._transaction() as conn:
            config, head, index, _ = self._load(conn)
            return {"schema": SCHEMA, "config": config, "head_sha256": head,
                    "capture_count": len(index), "sessions": index}

    def append(self, day, captured_at, roster, bars, *, evidence=None):
        info = _source_evidence({"kind": "canonical_csv"} if evidence is None else evidence)
        evidence_raw = encoded(info)
        if len(evidence_raw) > 4096:
            raise ValueError("oversized source evidence")
        with self._transaction(write=True) as conn:
            config, head, index, captures = self._load(conn, (day,))
            coverage = _validate_day(config, day, captured_at, roster, bars)
            if day in index:
                if index[day]["captured_at"] != captured_at or captures[day] != (roster, bars, evidence_raw):
                    raise ValueError("conflicting immutable daily capture")
                return {"replayed": True, **index[day], "coverage": coverage}
            if len(index) >= MAX_DAYS or (index and day <= next(reversed(index))):
                raise ValueError("archive capacity or chronological append violated")
            seq = len(index)+1
            receipt = _receipt(seq, day, captured_at, roster, bars, evidence_raw, head)
            conn.execute("INSERT INTO captures VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (seq, day, captured_at, roster, bars, evidence_raw, head, receipt))
            conn.execute("UPDATE archive SET count=?, head=? WHERE id=1", (seq, receipt))
            return {"replayed": False, "captured_at": captured_at, "receipt": receipt, "coverage": coverage,
                    "source_evidence": info}

    def append_batch(self, captures):
        """One immutable transaction: identical retries allowed, any conflict rolls back."""
        if not isinstance(captures, (list, tuple)) or not 1 <= len(captures) <= MAX_DAYS:
            raise ValueError("bounded daily batch required")
        days = [scan._day(r[0]) for r in captures]
        if days != sorted(set(days)):
            raise ValueError("batch sessions must be sorted and distinct")
        with self._transaction(write=True) as conn:
            config, head, index, existing = self._load(conn, tuple(days))
            rows = []
            seq = len(index)
            last_day = next(reversed(index), None)
            for day, captured_at, roster, bars, evidence in captures:
                info = _source_evidence(evidence)
                evidence_raw = encoded(info)
                if len(evidence_raw) > 4096:
                    raise ValueError("oversized source evidence")
                coverage = _validate_day(config, day, captured_at, roster, bars)
                if day in index:
                    if index[day]["captured_at"] != captured_at or existing[day] != (roster, bars, evidence_raw):
                        raise ValueError("conflicting immutable daily capture")
                    rows.append({"session": day, "replayed": True, **index[day], "coverage": coverage})
                    continue
                if seq >= MAX_DAYS or (last_day is not None and day <= last_day):
                    raise ValueError("archive capacity or chronological append violated")
                seq += 1
                receipt = _receipt(seq, day, captured_at, roster, bars, evidence_raw, head)
                conn.execute("INSERT INTO captures VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (seq, day, captured_at, roster, bars, evidence_raw, head, receipt))
                head, last_day = receipt, day
                rows.append({"session": day, "replayed": False, "captured_at": captured_at,
                             "receipt": receipt, "source_evidence": info, "coverage": coverage})
            conn.execute("UPDATE archive SET count=?, head=? WHERE id=1", (seq, head))
            return {"head_sha256": head, "capture_count": seq, "captures": rows}

    def append_vendor(self, day, captured_at, roster, vendor_raw, mapping):
        from .market_ingest import normalize

        bars, evidence = normalize(day, vendor_raw, mapping)
        return self.append(day, captured_at, roster, bars, evidence=evidence)

    def inputs(self, sessions, as_of):
        cutoff = scan._stamp(as_of)
        with self._transaction() as conn:
            config, _, index, captures = self._load(conn, tuple(sessions))
            manifest = _manifest(config, sessions, as_of)
            scan._config(manifest)
            known = [d for d in index if sessions[0] <= d <= sessions[-1]]
            if known != sessions:
                raise ValueError("archive does not match the separately declared exchange-session calendar")
            if any(scan._stamp(index[d]["captured_at"]) > cutoff for d in sessions):
                raise ValueError("archive evidence captured after requested as_of")
            return manifest, _combine(sessions, captures, 0, scan.ROSTER), _combine(sessions, captures, 1, scan.BARS)

    def export(self, sessions, as_of, out):
        manifest, roster, bars = self.inputs(sessions, as_of)
        out = Path(out)
        if out.exists() or out.is_symlink():
            raise FileExistsError("export destination already exists")
        # Validate before exclusive destination creation. Publish manifest last:
        # interrupted exports lack a usable manifest and cannot be mistaken for
        # complete scanner inputs or silently overwrite an earlier export.
        scan._load(manifest, roster, bars)
        out.mkdir(parents=True, exist_ok=False)
        for name, blob in (("roster.csv", roster), ("bars.csv", bars), ("manifest.json", encoded(manifest))):
            with (out / name).open("xb") as file:
                file.write(blob)
        return out

    def scan(self, sessions, as_of):
        return scan.scan(*self.inputs(sessions, as_of))


def _combine(sessions, captures, which, fields):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(fields)
    count = 0
    for d in sessions:
        for row in scan._rows(captures[d][which], fields):
            if count >= scan.MAX_ROWS:
                raise ValueError("combined scan exceeds row limit")
            writer.writerow(row)
            count += 1
    return output.getvalue().encode()


def configure_parser(p):
    cmds = p.add_subparsers(dest="archive_command", required=True)
    for action in ("init", "append", "append-vendor", "status", "export", "scan"):
        cmd = cmds.add_parser(action)
        cmd.add_argument("--db", type=Path, required=True)
        if action == "init":
            cmd.add_argument("--kind", choices=("declared_full", "sample", "synthetic"), required=True)
            cmd.add_argument("--scope", choices=("mainboard", "all"), default="mainboard")
            cmd.add_argument("--source", required=True)
            cmd.add_argument("--roster-source", required=True)
        elif action in ("append", "append-vendor"):
            cmd.add_argument("--session", required=True)
            cmd.add_argument("--captured-at", required=True)
            cmd.add_argument("--roster", type=Path, required=True)
            if action == "append":
                cmd.add_argument("--bars", type=Path, required=True)
            else:
                cmd.add_argument("--vendor", type=Path, required=True)
                cmd.add_argument("--mapping", type=Path, required=True)
        elif action in ("export", "scan"):
            cmd.add_argument("--calendar", type=Path, required=True)
            cmd.add_argument("--as-of", required=True)
            cmd.add_argument("--out", type=Path, required=True)


def _input_json(path):
    def unique_pairs(pairs):
        values = {}
        for k, v in pairs:
            if k in values:
                raise ValueError("duplicate JSON key")
            values[k] = v
        return values

    return json.loads(scan._read(path, 65536), object_pairs_hook=unique_pairs)


def run_cli(args):
    action = args.archive_command
    if action == "init":
        result = MarketArchive.create(args.db, kind=args.kind, scope=args.scope,
                                      source=args.source, roster_source=args.roster_source).status()
    else:
        archive = MarketArchive(args.db)
        if action == "append":
            result = archive.append(args.session, args.captured_at, scan._read(args.roster, MAX_DAY_BYTES),
                                    scan._read(args.bars, MAX_DAY_BYTES))
        elif action == "append-vendor":
            result = archive.append_vendor(args.session, args.captured_at, scan._read(args.roster, MAX_DAY_BYTES),
                                            scan._read(args.vendor, 16 << 20),
                                            _input_json(args.mapping))
        elif action == "status":
            result = archive.status()
        else:
            sessions = _input_json(args.calendar)
            if action == "export":
                result = {"exported": str(archive.export(sessions, args.as_of, args.out))}
            else:
                report = archive.scan(sessions, args.as_of)
                with args.out.open("xb") as file:
                    file.write(encoded(report))
                result = {"ranked": len(report["features"]), "coverage": report["coverage_status"]}
    print(encoded(result).decode(), end="")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    configure_parser(p)
    run_cli(p.parse_args(argv))


if __name__ == "__main__":
    main()
