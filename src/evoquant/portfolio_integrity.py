"""Conservative duplicate-economic-path guard for new portfolio research only."""

from __future__ import annotations

from fractions import Fraction

from .report import digest, encoded

CONTRACT = "evoquant.portfolio-research/2"
LEGACY_CONTRACT = "evoquant.portfolio-research/1"


def proportional_price_path(snapshot):
    """Hash the exact chronological open/close shape after dividing by first open.

    Decimal-to-rational arithmetic is exact and independent of file formatting,
    currency scale, volume, dates and Decimal context. This detects identical
    full-length proportional paths, not source identity or all correlations.
    """
    anchor = Fraction(snapshot.bars[0].open)
    path = []
    for bar in snapshot.bars:
        values = [Fraction(price) / anchor for price in (bar.open, bar.close)]
        path.append([[str(value.numerator), str(value.denominator)] for value in values])
    return digest(encoded(path))


class EconomicPaths:
    def __init__(self):
        self.by_label = {}
        self.by_hash = {}

    def add(self, label, snapshot):
        identity = proportional_price_path(snapshot)
        if identity in self.by_hash:
            raise ValueError(f"duplicate proportional economic price path: {self.by_hash[identity]} and {label}")
        self.by_hash[identity] = label
        self.by_label[label] = identity

    def declaration(self):
        return {
            "policy": "reject exact full-length proportional open/close paths, regardless of bytes, date labels or volume",
            "price_path_sha256": dict(sorted(self.by_label.items())),
            "economic_path_uniqueness_checked": True,
            "source_identity_verified": False,
            "source_vintage_verified": False,
            "calendar_verified": False,
            "currency_verified": False,
            "opening_tradability_verified": False,
            "independence_verified": False,
            "timing_assumption": "portfolio evaluation rows must align by observed date; training snapshots need not share dates; tradable denotes availability at that session's open; prior close/volume only inform target and cap",
            "limitations": [
                "distinct exact paths are not proof of distinct instruments, independent sources or diversified risk",
                "full-length exact proportional paths only; approximate copies and unequal-range overlap are not certified",
                "daily dates do not certify exchange calendars, timezones, overlapping session close/open ordering, source availability or vintage",
                "input tradable is an unverified caller declaration of opening availability, not a measured live event",
            ],
        }


def report_contract(report):
    """Explicit marker dispatch; original /1 files lacked this extension."""
    if "research_contract" not in report:
        return LEGACY_CONTRACT
    if report["research_contract"] != CONTRACT:
        raise ValueError("unsupported portfolio research contract")
    return CONTRACT
