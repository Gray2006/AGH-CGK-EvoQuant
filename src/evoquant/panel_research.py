"""Variable-universe daily panel diagnostics. Dates map to symbol -> (open, close)."""

from .rank_research import HORIZON, WINDOW, _rank, audit_samples, close_features


def panel_samples(panel, days, start, end):
    rows, coverage = [], []
    for entry in range(start + WINDOW + 1, end - HORIZON, HORIZON):
        prior = [panel[day] for day in days[entry - WINDOW - 1 : entry]]
        eligible = set(prior[0]).intersection(*prior[1:])
        # Freeze the signal population before checking realized label availability.
        signals = {s: close_features([day[s][1] for day in prior]) for s in sorted(eligible)}
        opening = panel[days[entry]]
        exit_day = panel[days[entry + HORIZON]]
        observed = [s for s in signals if s in opening and s in exit_day]
        coverage.append(
            {
                "entry": str(days[entry]),
                "signals": len(signals),
                "labels": len(observed),
                "unpriced": len(signals) - len(observed),
            }
        )
        if len(observed) < 3:
            continue
        target = _rank([exit_day[s][0] / opening[s][0] - 1 for s in observed])
        columns = zip(*(signals[s] for s in observed), strict=True)
        rows.append(([_rank(c) for c in columns], target))
    return rows, coverage


def panel_study(panel, train_size, test_size, gap=1):
    days = sorted(panel)
    if min(train_size, test_size) < WINDOW + HORIZON + 2 or gap < 1 or train_size + test_size + gap > len(days):
        raise ValueError("insufficient panel sessions or missing purge gap")
    folds = []
    train, train_counts = panel_samples(panel, days, 0, len(days))
    for start in range(train_size + gap, len(days) - test_size + 1, test_size):
        end = start + test_size
        # The training prefix includes only labels strictly before the gap.
        indices = {str(day): i for i, day in enumerate(days)}
        n = sum(c["labels"] >= 3 and indices[c["entry"]] + HORIZON < start - gap for c in train_counts)
        test, coverage = panel_samples(panel, days, start, end)
        result = audit_samples(train[:n], test, days, start - gap, start, end)
        # Missing exits must not silently turn a partial window into a passing audit.
        complete = all(c["labels"] >= 3 and c["labels"] * 100 >= 95 * c["signals"] for c in coverage)
        folds.append({**result, "coverage": coverage, "label_coverage_passed": complete})
    return folds


def exposure_path(panel):
    """Breadth-only research ceilings. No portfolio drawdown or assumed execution."""
    from .protection import Timing

    timing = Timing()
    days = sorted(panel)
    for i, day in enumerate(days):
        prior = [panel[d] for d in days[max(0, i - 21) : i]]
        expected = max(map(len, prior), default=0)
        ready = set(prior[0]).intersection(*prior[1:]) if len(prior) == 21 else set()
        short = sum(prior[-1][s][1] > prior[-6][s][1] for s in ready)
        long = sum(prior[-1][s][1] > prior[0][s][1] for s in ready)
        yield {"session": str(day), **timing.signal(short, long, len(ready), expected)}
