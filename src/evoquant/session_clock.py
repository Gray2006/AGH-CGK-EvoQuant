"""Explicit, provider-neutral session clocks for research and read-only quote evidence.

A supplied calendar is a declared schedule, not certified exchange data. Never
infer open/closed dates outside its coverage or fill in missing sessions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONES = {"CN_A": "Asia/Shanghai", "HK_EQUITY": "Asia/Hong_Kong", "US_EQUITY": "America/New_York", "CRYPTO_SPOT": "UTC"}
SCHEMA = "evoquant.session-clock/1"


def _day(value: str) -> date:
    if type(value) is not str:
        raise ValueError("canonical date required")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("canonical date required")
    return day


def _stamp(value: str) -> datetime:
    if type(value) is not str or len(value) != 20 or not value.endswith("Z"):
        raise ValueError("canonical UTC timestamp required")
    d = datetime.fromisoformat(value)
    if d.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("canonical UTC timestamp required")
    return d


def _aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware instant required")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class SessionClock:
    market: str
    source: str
    known_at: datetime
    first_day: date
    last_day: date
    sessions: tuple[tuple[date, tuple[tuple[datetime, datetime], ...]], ...]

    @classmethod
    def from_dict(cls, obj: dict) -> SessionClock:
        expected = {"schema", "market", "source", "known_at", "first_day", "last_day", "sessions"}
        if type(obj) is not dict or set(obj) != expected or obj["schema"] != SCHEMA:
            raise ValueError("invalid calendar schema")
        if type(obj["market"]) is not str or obj["market"] not in ZONES:
            raise ValueError("unsupported market")
        if type(obj["source"]) is not str or not obj["source"].strip() or len(obj["source"]) > 300:
            raise ValueError("calendar provenance required")
        first, last = _day(obj["first_day"]), _day(obj["last_day"])
        days = (last - first).days + 1
        if not 1 <= days <= 732 or last == date.max:
            raise ValueError("calendar coverage must span 1 to 732 explicitly declared dates")
        published, zone = _stamp(obj["known_at"]), ZoneInfo(ZONES[obj["market"]])
        rows = obj["sessions"]
        if type(rows) is not list or len(rows) != days:
            raise ValueError("every coverage date must be present, including closed dates")
        parsed = []
        for i, row in enumerate(rows):
            if type(row) is not dict or set(row) != {"date", "intervals"}:
                raise ValueError("invalid calendar row")
            day = _day(row["date"])
            if day != first + timedelta(days=i):
                raise ValueError("calendar dates must be unique, complete and ordered")
            pairs = row["intervals"]
            if type(pairs) is not list or len(pairs) > 8:
                raise ValueError("invalid intervals")
            intervals = []
            for pair in pairs:
                if type(pair) is not list or len(pair) != 2:
                    raise ValueError("interval requires open and close")
                start, end = map(_stamp, pair)
                local_start = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
                local_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
                if not local_start <= start < end <= local_end or (intervals and start <= intervals[-1][1]):
                    raise ValueError("intervals must be nonempty, ordered, disjoint and within the local date")
                intervals.append((start, end))
            parsed.append((day, tuple(intervals)))
        return cls(obj["market"], obj["source"], published, first, last, tuple(parsed))

    @classmethod
    def from_path(cls, path) -> SessionClock:
        """Load a bounded, explicitly supplied local file; never follow a URL."""
        import json
        from pathlib import Path

        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
            raise ValueError("calendar must be a regular local JSON file <=512 KiB")

        def unique(pairs):
            data = {}
            for key, value in pairs:
                if key in data:
                    raise ValueError("duplicate calendar field")
                data[key] = value
            return data

        with path.open("rb") as stream:
            raw = stream.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ValueError("calendar exceeds 512 KiB")
        try:
            return cls.from_dict(json.loads(raw, object_pairs_hook=unique))
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone data is unavailable; install the optional calendar extra") from exc

    def _row(self, now: datetime):
        now = _aware(now)
        day = now.astimezone(ZoneInfo(ZONES[self.market])).date()
        if now < self.known_at or not self.first_day <= day <= self.last_day:
            return now, day, None
        return now, day, self.sessions[(day - self.first_day).days][1]

    def state(self, now: datetime) -> str:
        now, _, intervals = self._row(now)
        if intervals is None:
            return "unknown"
        if not intervals:
            return "closed_date"
        if now < intervals[0][0]:
            return "before_open"
        if now >= intervals[-1][1]:
            return "after_close"
        if any(start <= now < end for start, end in intervals):
            return "open"
        return "session_break"

    def assess(self, now: datetime, source_time: datetime | None, *, max_age_seconds: int = 90) -> dict:
        """Keep calendar state, source age and evidence eligibility separate."""
        now, _, intervals = self._row(now)
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 3600:
            raise ValueError("invalid max source age")
        state = self.state(now)
        observed = _aware(source_time) if source_time is not None else None
        age = (now - observed).total_seconds() if observed is not None else None
        status = (
            "unavailable"
            if age is None
            else "clock_skew"
            if age < 0
            else "recent"
            if age <= max_age_seconds
            else "stale"
        )
        # A previous-session observation or current lunch-break minute cannot be fresh evidence
        # for the next open interval, even if it is only a few seconds old.
        usable = (
            state == "open" and status == "recent" and any(start <= observed <= now < end for start, end in intervals)
        )
        return {
            "market": self.market,
            "calendar_state": state,
            "source_status": status,
            "age_seconds": age,
            "eligible_current_interval": bool(usable),
            "calendar_source": self.source,
        }

    def outcome_day(self, issued_on: str, offset: int, *, as_of: datetime) -> str | None:
        """Return the nth later session only if its scheduled last interval is closed as of cutoff.

        Missing calendar coverage, unknown provenance time and incomplete future sessions return None.
        Offset 1 means the first later trading date, never the next calendar date.
        """
        origin, now = _day(issued_on), _aware(as_of)
        if type(offset) is not int or offset < 1 or offset > 732:
            raise ValueError("invalid session offset")
        if now < self.known_at or not self.first_day <= origin <= self.last_day:
            return None
        if not self.sessions[(origin - self.first_day).days][1]:
            raise ValueError("issued_on must be a declared trading date")
        count = 0
        for day, intervals in self.sessions:
            if day <= origin or not intervals:
                continue
            count += 1
            if count == offset:
                return day.isoformat() if intervals[-1][1] <= now else None
        return None


def main(argv=None):
    """Offline CLI; no retrieval, network access, execution, or order routing."""
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calendar", type=Path)
    parser.add_argument("--as-of", required=True, type=_stamp)
    parser.add_argument("--source-time", type=_stamp)
    parser.add_argument("--issued-on")
    parser.add_argument("--offset", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        cal = SessionClock.from_path(args.calendar)
        result = cal.assess(args.as_of, args.source_time)
        if args.issued_on:
            result["outcome_day"] = cal.outcome_day(args.issued_on, args.offset, as_of=args.as_of)
    except (ValueError, TypeError, OSError, OverflowError, ZoneInfoNotFoundError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
