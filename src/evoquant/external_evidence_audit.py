"""Conservative, read-only reuse guard for frozen external strategy episodes.

New additive contract: legacy external validation and commitments retain their
original bytes and meaning. The guard checks inputs, not candidate outcomes.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from . import ENGINE_CONTRACT_VERSION
from .independent_validation import PreparedValidation, prepare_validation, validation_report_prepared
from .portfolio_integrity import proportional_price_path
from .report import digest, encoded
from .strategy_research import REPORT_LIMIT, read_object, write_report

AUDIT_SCHEMA = "evoquant.external-evidence-audit/1"
VALIDATION_SCHEMA = "evoquant.external-evidence-validation/1"
CONSTRAINED_SCHEMA = "evoquant.external-validation-constrained-result/1"
# Fixed before any candidate outcome: a complete 20-close trend warmup plus
# two observations. This deliberately fails conservative even for a flat path.
WINDOW = 22
POLICY = "exact proportional open/close shape in any contiguous 22-observation window across episodes"


def _ratio(a, b) -> bytes:
    q = Fraction(a) / Fraction(b)
    return f"{q.numerator}/{q.denominator}".encode("ascii")


def _window_hashes(snapshot):
    """Equal fingerprints imply identical rational relative price shapes.

    Alternating close/open and next-open/open ratios determine every price in
    a window up to a common positive scalar. The boundary transition before
    the first open is deliberately omitted. Dates, volumes and execution
    flags are *not* used to disguise a reused price path.
    """
    bars = snapshot.bars
    tokens: list[bytes] = []
    for i, bar in enumerate(bars):
        if i:
            tokens.append(_ratio(bar.open, bars[i - 1].open))
        tokens.append(_ratio(bar.close, bar.open))
    for offset in range(len(bars) - WINDOW + 1):
        start = 2 * offset
        stop = start + 2 * WINDOW - 1
        yield hashlib.sha256(b"evoquant-price-window/1|" + b"|".join(tokens[start:stop])).hexdigest()


def _span(snapshot, offset):
    return {
        "start_index": offset,
        "stop_index_exclusive": offset + WINDOW,
        "first": str(snapshot.bars[offset].day),
        "last": str(snapshot.bars[offset + WINDOW - 1].day),
    }


def audit_prepared(prepared: PreparedValidation) -> dict:
    """Inspect exactly the validated snapshot objects passed to the outcome phase.

    No replay, scores, returns, learning, selection or external connections.
    With bounded existing manifest sizes, memory is proportional to the
    number of window identities. Emit at most one deterministic witness per
    pair so periodic/flat histories cannot inflate report size.
    """
    seen: dict[str, dict[str, int]] = {}
    pairs: dict[tuple[str, str], tuple[str, int, int]] = {}
    records = {}
    checked = 0
    for label, (snapshot, _, _) in sorted(prepared.data.items()):
        records[label] = {
            "data_sha256": digest(snapshot.raw),
            "full_proportional_price_path_sha256": proportional_price_path(snapshot),
            "observations": len(snapshot.bars),
            "checked_windows": len(snapshot.bars) - WINDOW + 1,
        }
        for offset, fingerprint in enumerate(_window_hashes(snapshot)):
            checked += 1
            owners = seen.setdefault(fingerprint, {})
            if label in owners:
                continue
            for prior_label, prior_offset in owners.items():
                pairs.setdefault((prior_label, label), (fingerprint, prior_offset, offset))
            owners[label] = offset
    witnesses = []
    for (a, b), (fingerprint, start_a, start_b) in sorted(pairs.items()):
        witnesses.append(
            {
                "episode_a": a,
                "episode_b": b,
                "window_sha256": fingerprint,
                "a": _span(prepared.data[a][0], start_a),
                "b": _span(prepared.data[b][0], start_b),
                "full_length_paths_equal": (
                    records[a]["full_proportional_price_path_sha256"]
                    == records[b]["full_proportional_price_path_sha256"]
                ),
            }
        )
    reasons = []
    if witnesses:
        reasons.append("cross_episode_price_path_reuse")
    if not prepared.independent:
        reasons.append("legacy_independence_prerequisites_not_met")
    result = {
        "schema": AUDIT_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "manifest_sha256": digest(encoded(prepared.manifest)),
        "policy": POLICY,
        "window_observations": WINDOW,
        "total_checked_windows": checked,
        "date_ranges_overlap": prepared.overlapping,
        "episodes": records,
        "reused_path_pairs": witnesses,
        "conditional_inference_allowed": not reasons,
        "status": "descriptive_only" if reasons else "conditional_on_external_independence",
        "reasons": reasons,
        "independence_verified": False,
        "outcomes_evaluated": False,
        "model_calls": 0,
        "automatic_deployment": False,
        "warning": (
            "Exact proportional paths only. A matching flat or repetitive path also blocks inference. "
            "Different paths do not prove independence, market authenticity, source vintage, prior registration "
            "or profitability. Approximate, shuffled and shorter copies are not excluded. "
            "No episode is silently deleted or promoted, and no candidate is selected by this audit."
        ),
    }
    result["audit_sha256"] = digest(encoded(result))
    return result


def audit_report(manifest: Path) -> dict:
    return audit_prepared(prepare_validation(manifest))


def audited_validation_report(manifest: Path) -> dict:
    """Reuse the same prepared snapshot objects, with a stricter inference gate."""
    prepared = prepare_validation(manifest)
    audit = audit_prepared(prepared)
    # Keep every hypothesis and episode. A blocked panel still yields ordinary
    # descriptive outcomes, but never a sign p-value or Holm decision.
    constrained = validation_report_prepared(replace(prepared, independent=audit["conditional_inference_allowed"]))
    constrained["schema"] = CONSTRAINED_SCHEMA
    constrained["warning"] += " Additional price-path reuse gate; verify via the new audited contract only."
    return {
        "schema": VALIDATION_SCHEMA,
        "engine_version": ENGINE_CONTRACT_VERSION,
        "audit": audit,
        "constrained_result": constrained,
        "automatic_deployment": False,
        "research_only": True,
    }


def verify(manifest: Path, report: dict) -> bool:
    try:
        schema = report["schema"]
        if schema not in {AUDIT_SCHEMA, VALIDATION_SCHEMA}:
            return False
        expected = audit_report(manifest) if schema == AUDIT_SCHEMA else audited_validation_report(manifest)
        return encoded(expected) == encoded(report)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for command in ("preflight", "validate", "verify"):
        action = actions.add_parser(command)
        action.add_argument("--manifest", type=Path, required=True)
        if command == "verify":
            action.add_argument("report", type=Path)
        else:
            action.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "verify":
            if not verify(args.manifest, read_object(args.report, REPORT_LIMIT)):
                raise ValueError("audited validation differs on recomputation")
            print("verified")
        else:
            report = (
                audit_report(args.manifest) if args.action == "preflight" else audited_validation_report(args.manifest)
            )
            write_report(args.out, report)
            print(args.out)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
