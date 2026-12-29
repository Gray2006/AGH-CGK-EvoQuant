"""Conservative training-only parameter plateaus and descriptive paired holdout evidence."""

from decimal import Decimal, localcontext

D = Decimal
BLOCK_SIZE = 10
MIN_BLOCKS = 12
MIN_FOLDS = 4


def plateau(grid, variants, trials):
    """Require immediate neighbours on BOTH sides of every varying axis.

    Score is the worst cost-stressed return over the centre and neighbours.
    A boundary, isolated peak, risk stop or more than 5 percentage points of
    local return dispersion fails. No holdout data enters this selection.
    """
    axes = grid["parameters"]
    dimensions = [name for name, values in axes.items() if len(values) > 1]
    coordinates = [tuple(dict(v.parameters)[name] for name in axes) for v in variants]
    by_coordinate = {coord: i for i, coord in enumerate(coordinates)}
    records = []
    for i, coordinate in enumerate(coordinates):
        neighbours = []
        complete = bool(dimensions)
        for j, (name, values) in enumerate(axes.items()):
            if len(values) == 1:
                continue
            k = values.index(coordinate[j])
            if not 0 < k < len(values) - 1:
                complete = False
            for adjacent in (k - 1, k + 1):
                if 0 <= adjacent < len(values):
                    other = coordinate[:j] + (values[adjacent],) + coordinate[j + 1 :]
                    neighbours.append(by_coordinate[other])
        local = [i, *neighbours]
        scores = [min(D(trials[j]["base"]["net_return"]), D(trials[j]["double_cost"]["net_return"])) for j in local]
        with localcontext() as ctx:
            ctx.prec = 40
            spread = max(scores) - min(scores)
        reasons = []
        if not complete:
            reasons.append("incomplete_neighbourhood")
        if not all(trials[j]["eligible"] for j in local):
            reasons.append("ineligible_local_candidate")
        if spread > D("0.05"):
            reasons.append("return_dispersion_above_5pp")
        records.append(
            {
                "candidate": trials[i]["candidate"],
                "neighbours": [trials[j]["candidate"] for j in neighbours],
                "worst_local_return": str(min(scores)),
                "local_return_spread": str(spread),
                "eligible": not reasons,
                "reasons": reasons,
            }
        )
    eligible = [i for i, r in enumerate(records) if r["eligible"]]
    chosen = min(
        eligible,
        key=lambda i: (
            -D(records[i]["worst_local_return"]),
            D(records[i]["local_return_spread"]),
            D(trials[i]["base"]["max_drawdown"]),
            records[i]["candidate"],
        ),
        default=None,
    )
    return chosen, records


def paired_excess(candidate, comparator, initial):
    """Pair actual simulated equity changes by date, including zero-exposure days."""
    left, right = candidate["curve"], comparator["curve"]
    if len(left) != len(right):
        raise ValueError("paired holdouts must have equal session counts")
    previous_left = previous_right = D(initial)
    rows = []
    with localcontext() as ctx:
        ctx.prec = 40
        for a, b in zip(left, right, strict=True):
            if a["date"] != b["date"]:
                raise ValueError("paired holdout dates differ")
            x, y = D(a["equity"]), D(b["equity"])
            # Bankrupt paths do not define subsequent simple returns.
            if previous_left <= 0 or previous_right <= 0:
                return None
            rows.append({"date": a["date"], "excess": str(x / previous_left - y / previous_right)})
            previous_left, previous_right = x, y
    return rows


def block_summary(folds):
    """Non-overlapping within-fold blocks; never bridge a purge or cash reset.

    This is descriptive dispersion, not independent samples, p-values, a
    confidence interval or a significance test.  Sparse evidence abstains.
    """
    blocks = []
    count = 0
    folds_with_blocks = 0
    with localcontext() as ctx:
        ctx.prec = 40
        for rows in folds:
            if rows is None:
                return {"status": "undefined_equity_return", "inference": False}
            count += len(rows)
            size = len(rows) // BLOCK_SIZE
            folds_with_blocks += bool(size)
            for i in range(size):
                block = rows[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
                blocks.append(sum(D(r["excess"]) for r in block) / BLOCK_SIZE)
        result = {
            "status": "descriptive_only"
            if len(blocks) >= MIN_BLOCKS and folds_with_blocks >= MIN_FOLDS
            else "insufficient_block_evidence",
            "sessions": count,
            "complete_blocks": len(blocks),
            "folds_with_blocks": folds_with_blocks,
            "discarded_tail_sessions": count - len(blocks) * BLOCK_SIZE,
            "block_size": BLOCK_SIZE,
            "inference": False,
        }
        if result["status"] == "descriptive_only":
            result.update(
                {
                    "mean_block_daily_excess": str(sum(blocks) / len(blocks)),
                    "minimum_block_daily_excess": str(min(blocks)),
                    "maximum_block_daily_excess": str(max(blocks)),
                    "positive_blocks": sum(b > 0 for b in blocks),
                }
            )
    return result
