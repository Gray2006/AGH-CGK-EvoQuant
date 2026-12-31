"""Extractive evidence lookup and read-only, portable service summaries."""

import os
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from .financial_cognition import _exact, _text, evaluate, read
from .financial_intent import classify
from .report import digest, encoded

TOPICS = {
    "行业": "sector_member",
    "板块": "sector_member",
    "供应": "supplies",
    "采购": "buys_from",
    "竞争": "competes_with",
    "事件": "event_link",
    "趋势": "trend",
    "敞口": "exposed_to",
}


def answer(data, question):
    query = _text(question).strip().casefold()
    report = evaluate(data.get("cognition", data))
    target = report["request"]["instrument"]
    topics = {predicate for name, predicate in TOPICS.items() if name in query}
    tokens = set(re.findall(r"[a-z0-9._-]+|[\u4e00-\u9fff]{2,}", query)) - {target.casefold()}
    inferred = classify(query) if not topics else None
    if inferred:
        topics.add(inferred)
    links = {path["nodes"][1]: path["evidence_ids"][0] for path in report["declared_world_paths"]}
    identifiers = set(re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", query))
    outside = bool(topics and identifiers - {target.casefold()})
    facts = {row["id"]: row for row in report["as_of_evidence"]}
    matches = []
    for fact in report["as_of_evidence"]:
        if outside or fact["subject"] not in {target, *links}:
            continue
        description = (fact["predicate"] + " " + fact["object"]).casefold()
        hits = sum(token in description for token in tokens)
        if fact["predicate"] in topics or (not topics and hits):
            matches.append((fact["subject"] == target, hits, fact))
    matches.sort(key=lambda t: (t[0], t[1], t[2]["available_at"]), reverse=True)
    conflict = any(f["key"] in report["conflicts"] for _, _, f in matches)
    cited = {}
    for _, _, fact in matches:
        chain = [fact] if fact["subject"] == target else [facts[links[fact["subject"]]], fact]
        if len(set(cited) | {r["id"] for r in chain}) <= 5:
            cited.update({r["id"]: r for r in chain})
    citations = list(cited.values())
    status = "conflict" if conflict else "cited" if citations else "unknown"
    output = {
        "schema": "evoquant.evidence-answer/1",
        "question": question,
        "intent": sorted(topics),
        "routing": "out_of_scope" if outside else "bigram_nb" if inferred else "literal",
        "request": report["request"],
        "dataset_kind": report["dataset_kind"],
        "status": status,
        "citations": citations,
        "answer": "证据存在冲突，需复核"
        if conflict
        else "；".join(f"{f['subject']} · {f['predicate']} · {f['object']} [{f['id']}]" for f in citations)
        or "当前时点没有匹配证据",
        "source_verified": False,
        "model_calls": 0,
        "execution_enabled": False,
    }
    output["receipt_id"] = digest(encoded(output))
    return output


FIELDS = ("enabled", "status", "runs", "checked", "next", "completed", "as_of", "decision", "failures", "receipt")


def snapshot(workspace):
    from .shadow_service import status

    current = status(workspace)
    report = {
        "schema": "evoquant.service-summary/1",
        "exported": int(time.time()),
        "state": {k: current.get(k) for k in FIELDS},
    }
    report["checksum"] = digest(encoded(report))
    return report


def inspect_summary(report):
    _exact(report, "schema exported state checksum")
    payload = {k: v for k, v in report.items() if k != "checksum"}
    if report["schema"] != "evoquant.service-summary/1" or digest(encoded(payload)) != report["checksum"]:
        raise ValueError("invalid server summary")
    state = report["state"]
    _exact(state, " ".join(FIELDS))
    now = int(time.time())
    if type(report["exported"]) is not int or not 0 <= report["exported"] <= now + 60:
        raise ValueError("invalid export time")
    for key in ("runs", "failures", "checked", "next", "completed"):
        value = state[key]
        if value is None and key in ("checked", "completed"):
            continue
        if type(value) is not int or value < 0 or value > now + 86460:
            raise ValueError("invalid service counter or clock")
    if type(state["enabled"]) is not bool or state["status"] not in (
        "scheduled",
        "disabled",
        "completed",
        "unchanged",
        "retry",
    ):
        raise ValueError("invalid service state")
    if state["decision"] not in (None, "retain_baseline", "review_only", "paused"):
        raise ValueError("invalid decision")
    if state["receipt"] is not None and not re.fullmatch("[a-f0-9]{64}", state["receipt"]):
        raise ValueError("invalid receipt")
    if state["as_of"] is not None:
        from .financial_cognition import _time

        _time(state["as_of"])
    return {
        **report,
        "stale": now - report["exported"] > 600 or bool(state["enabled"] and now > state["next"] + 60),
        "identity_verified": False,
        "execution_enabled": False,
    }


def publish_summary(workspace, path):
    return _write(snapshot(workspace), path)


def _write(report, path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("redirected status target")
    if path.exists():
        previous = inspect_summary(read(path))
        if previous["exported"] > report["exported"]:
            raise ValueError("older server snapshot")
    with NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(encoded(report))
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)
    return report


def sync_summary(host, path):
    """Use the operator's existing SSH config. No credentials or arbitrary remote paths."""
    import subprocess
    from tempfile import TemporaryDirectory

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", host):
        raise ValueError("expected a configured SSH alias")
    with TemporaryDirectory() as folder:
        local = Path(folder) / "status.json"
        try:
            subprocess.run(
                [
                    "scp",
                    "-q",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ForwardAgent=no",
                    "-o",
                    "ConnectTimeout=10",
                    f"{host}:/var/lib/evo-shadow/status.json",
                    str(local),
                ],
                check=True,
                timeout=25,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.SubprocessError as error:
            raise ValueError("summary transfer failed") from error
        if local.stat().st_size > 8192:
            raise ValueError("oversize status")
        report = read(local)
        if inspect_summary(report)["stale"]:
            raise ValueError("stale remote summary")
        return _write(report, path)
