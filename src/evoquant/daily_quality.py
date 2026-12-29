"""Conservative review flags for daily bars, independent of research outcomes."""


def daily_quality(bars, market_code):
    """Observed daily prefix only. Flag discontinuities for review, never impute prices."""
    if not bars:
        raise ValueError("daily quality requires an observed session")
    issues = {}
    longest_gap = 0
    active = 0
    repeated = 0

    def flag(code, bar):
        issues.setdefault(code, str(bar.day))

    for i, bar in enumerate(bars):
        active += int(bar.tradable)
        if max(bar.open, bar.close) >= 2 * min(bar.open, bar.close):
            flag("intraday_discontinuity", bar)
        if not i:
            continue
        prev = bars[i - 1]
        gap = (bar.day - prev.day).days
        longest_gap = max(longest_gap, gap)
        if market_code == "CRYPTO_SPOT" and gap > 1:
            flag("missing_daily_bar", bar)
        if max(bar.open, prev.close) >= 2 * min(bar.open, prev.close):
            flag("overnight_discontinuity", bar)
        duplicate = (bar.open, bar.close, bar.volume) == (prev.open, prev.close, prev.volume)
        repeated = repeated + 1 if duplicate and bar.tradable and prev.tradable else 0
        if repeated >= 4:
            flag("repeated_quotes", bar)
    if not active:
        flag("no_tradable_sessions", bars[-1])
    return {
        "policy": "daily-quality/1",
        "through": str(bars[-1].day),
        "active_sessions": active,
        "max_calendar_gap_days": longest_gap,
        "calendar_checked": market_code == "CRYPTO_SPOT",
        "issues": issues,
    }
