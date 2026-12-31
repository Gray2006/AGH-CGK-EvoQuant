"""Local prediction receipts. A local clock cannot attest market availability."""

from datetime import UTC, datetime

from .report import digest, encoded
from .research_models import _features, _predict

MAX_AGE = 7


def _now():
    return datetime.now(UTC)


def observe(db, state, rows, source=None):
    """Issue only at the latest observed endpoint. Replay never inserts rows."""
    symbol = state["symbol"]
    writing = source is not None
    if writing:
        db.execute("""CREATE TABLE IF NOT EXISTS observation_batches(
            symbol TEXT, n INTEGER, issued TEXT NOT NULL, source TEXT NOT NULL,
            receipt TEXT NOT NULL, PRIMARY KEY(symbol,n))""")
        db.execute("""CREATE TABLE IF NOT EXISTS observation_heads(
            symbol TEXT PRIMARY KEY, receipt TEXT NOT NULL)""")
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_batches'").fetchone()
    batches = (
        db.execute(
            "SELECT n,issued,source,receipt FROM observation_batches WHERE symbol=? ORDER BY n", (symbol,)
        ).fetchall()
        if exists
        else []
    )
    if exists:
        head = db.execute("SELECT receipt FROM observation_heads WHERE symbol=?", (symbol,)).fetchone()
        if head != ((batches[-1][3],) if batches else None):
            raise ValueError("forecast ledger head mismatch")
    now = _now()
    if writing and (not batches or batches[-1][0] < len(rows)):
        batches.append((len(rows), now.isoformat(), source, None))
    prices = [v for _, v in rows]
    frozen = state["frozen"]["horizons"]
    model_id = digest(encoded(state["frozen"]))
    active = {m["horizon"]: [] for m in frozen}
    previous = None
    last_time = None
    stale = 0
    latest = None
    for n, stamp, sha, saved in batches:
        issued = datetime.fromisoformat(stamp)
        if (
            issued.tzinfo != UTC
            or not state["origin"] <= n <= len(rows)
            or (last_time is not None and issued < last_time)
            or issued > now
        ):
            raise ValueError("invalid forecast batch chronology")
        last_time = issued
        day = issued.date()
        age = (day - datetime.fromisoformat(rows[n - 1][0]).date()).days
        if age < 0:
            raise ValueError("forecast predates source")
        latest = {
            "symbol": symbol,
            "through": rows[n - 1][0],
            "observations": n,
            "issued": stamp,
            "source_sha256": sha,
            "previous": previous,
            "model_id": model_id,
            "age_days": age,
            "forecasts": [],
        }
        if age > MAX_AGE:
            stale += 1
        else:
            features = _features(prices, n - 1)
            for m in frozen:
                h = m["horizon"]
                if active[h] and active[h][-1]["target"] >= n:
                    continue
                entry = {
                    "horizon": h,
                    "index": n - 1,
                    "target": n - 1 + h,
                    "issued": stamp,
                    "probability": _predict(m["weights"], features),
                }
                latest["forecasts"].append(entry)
                active[h].append(entry)
        previous = digest(encoded(latest))
        if saved is None and writing:
            db.execute("INSERT INTO observation_batches VALUES(?,?,?,?,?)", (symbol, n, stamp, sha, previous))
            db.execute("INSERT OR REPLACE INTO observation_heads VALUES(?,?)", (symbol, previous))
        elif previous != saved:
            raise ValueError("forecast receipt mismatch")
    if batches and batches[-1][0] != len(rows):
        raise ValueError("forecast ledger does not match quote history")
    scores = []
    for h, predictions in active.items():
        pending = None
        excluded = 0
        losses = []
        for item in predictions:
            i, j = item["index"], item["target"]
            # Reject the entire interval if *any* intervening price was backfilled.
            if i + 1 < len(rows) and rows[i + 1][0] <= item["issued"][:10]:
                excluded += 1
            elif j >= len(rows):
                pending = {**item, "through": rows[i][0]}
            else:
                y = int(prices[j] > prices[i])
                losses.append((item["probability"] - y) ** 2)
        scores.append(
            {
                "horizon": h,
                "issued": len(predictions),
                "pending": pending,
                "excluded_backfill": excluded,
                "scored": len(losses),
                "brier": sum(losses) / len(losses) if losses else None,
                "neutral_brier": 0.25 if losses else None,
            }
        )
    return {
        "schema": "evoquant.local-forecast/1",
        "latest": latest,
        "receipt_id": previous,
        "batches": len(batches),
        "stale_batches": stale,
        "scores": scores,
        "external_time_verified": False,
        "independence_verified": False,
        "deployment_allowed": False,
        "execution_enabled": False,
    }
