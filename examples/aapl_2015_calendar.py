"""Reconstruct the specified two-month regular-session calendar independently of price CSV."""

import argparse
import csv
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    # Nasdaq ETA2015-36: April 3, 2015 closed for Good Friday.
    # Nasdaq Opening/Closing Cross fact sheet: 09:30–16:00 Eastern regular session.
    # Nasdaq DTM2015-4: daylight saving time begins March 8.
    ny = ZoneInfo("America/New_York")
    day = date(2015, 3, 2)
    with args.out.open("x", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["market", "instrument", "currency", "date", "open_at", "close_at"])
        while day <= date(2015, 4, 30):
            if day.weekday() < 5 and day != date(2015, 4, 3):
                start = datetime.combine(day, time(9, 30), ny).astimezone(UTC)
                end = datetime.combine(day, time(16), ny).astimezone(UTC)
                writer.writerow(
                    [
                        "US_EQUITY",
                        "AAPL",
                        "USD",
                        day.isoformat(),
                        start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    ]
                )
            day += timedelta(days=1)


if __name__ == "__main__":
    main()
