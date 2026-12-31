"""Append-only retrospective challengers. Never reuse assessment labels for updates."""

import json

from .report import digest, encoded
from .research_models import _features, _predict, diagnostics

LEARN = 60
WINDOW = 110
VERSION = "forward-logistic-v1"


def _initial(symbol, rows):
    frozen = diagnostics([price for _, price in rows])
    return {
        "version": VERSION,
        "symbol": symbol,
        "origin": len(rows),
        "frozen": frozen,
        "frozen_through": rows[-1][0],
        "processed": len(rows),
        "prefix": digest(encoded(rows)),
        "models": _fresh_models(frozen),
    }


def _fresh_models(frozen):
    return [
        {
            "horizon": item["horizon"],
            "weights": item["weights"].copy(),
            "updates": 0,
            "scored": 0,
            "loss": 0.0,
            "reference_loss": 0.0,
            "window_loss": 0.0,
            "window_reference": 0.0,
            "last_window": None,
            "rollback": None,
        }
        for item in frozen["horizons"]
    ]


def _advance(state, rows):
    prices = [price for _, price in rows]
    for i in range(state["processed"], len(rows)):
        position = (i - state["origin"]) % WINDOW
        fit = position < LEARN
        # Use only fully matured, non-overlapping observations. The first
        # ten new prices warm up features without borrowing evaluation data.
        offset = position - 10 if fit else position - LEARN + 1
        for model, base in zip(state["models"], state["frozen"]["horizons"], strict=True):
            h = model["horizon"]
            if offset < h or offset % h:
                continue
            x = _features(prices, i - h)
            y = int(prices[i] > prices[i - h])
            p = _predict(model["weights"], x)
            if fit:
                if model["rollback"] is None:
                    model["weights"] = [w + 0.025 * (y - p) * v for w, v in zip(model["weights"], x, strict=True)]
                    model["updates"] += 1
                continue
            loss = (p - y) ** 2
            reference = (_predict(base["weights"], x) - y) ** 2
            model["scored"] += 1
            model["loss"] += loss
            model["reference_loss"] += reference
            model["window_loss"] += loss
            model["window_reference"] += reference
            if position == WINDOW - 1:
                n = (WINDOW - LEARN) // h
                model["last_window"] = {
                    "end": rows[i][0],
                    "count": n,
                    "brier": model["window_loss"] / n,
                    "baseline_brier": model["window_reference"] / n,
                }
                if model["rollback"] is None and model["window_loss"] >= model["window_reference"]:
                    model["rollback"] = {**model["last_window"], "rejected_weights": model["weights"]}
                    model["weights"] = base["weights"].copy()
                model["window_loss"] = model["window_reference"] = 0.0
    state["processed"] = len(rows)
    state["prefix"] = digest(encoded(rows))


def _read(db, symbol, rows):
    row = db.execute("SELECT payload,checksum FROM forward_models WHERE symbol=?", (symbol,)).fetchone()
    if not row:
        raise ValueError("no frozen model for this series")
    payload, checksum = row
    if digest(payload.encode()) != checksum:
        raise ValueError("forward model checksum mismatch")
    state = json.loads(payload)
    if (
        state["version"] != VERSION
        or state["symbol"] != symbol
        or state["processed"] != len(rows)
        or digest(encoded(rows)) != state["prefix"]
    ):
        raise ValueError("model and history disagree")
    return state


def update(db, symbol, old, rows):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forward_models'").fetchone()
    db.execute(
        "CREATE TABLE IF NOT EXISTS forward_models(symbol TEXT PRIMARY KEY,payload TEXT NOT NULL,checksum TEXT NOT NULL)"
    )
    if not exists:
        # Preserve the previous preview's last diagnostics for every cached symbol.
        for (prior,) in db.execute("SELECT DISTINCT symbol FROM quotes").fetchall():
            series = db.execute("SELECT day,price FROM quotes WHERE symbol=? ORDER BY day", (prior,)).fetchall()
            _save(db, _initial(prior, series))
    state = _read(db, symbol, old) if old else _initial(symbol, rows)
    if not old or len(rows) > len(old):
        _advance(state, rows)
        _save(db, state)
    return state


def _save(db, state):
    payload = encoded(state)
    db.execute(
        "INSERT OR REPLACE INTO forward_models VALUES (?,?,?)", (state["symbol"], payload.decode(), digest(payload))
    )


def replay(db, symbol, rows):
    stored = _read(db, symbol, rows)
    rebuilt = _initial(symbol, rows[: stored["origin"]])
    _advance(rebuilt, rows)
    if encoded(stored) != encoded(rebuilt):
        raise ValueError("forward replay mismatch")
    return rebuilt


def summary(state, rows):
    n = state["processed"] - state["origin"]
    result = {
        "version": VERSION,
        "through": rows[-1][0],
        "frozen_through": state["frozen_through"],
        "new_observations": n,
        "completed_windows": n // WINDOW,
        "next_phase": "learn" if n % WINDOW < LEARN else "evaluate",
        "state_id": digest(encoded(state)),
        "deployment_allowed": False,
        "restart_trials": _window_trials(state, rows),
        "models": [],
    }
    for model in state["models"]:
        count = model["scored"]
        result["models"].append(
            {
                "horizon": model["horizon"],
                "updates": model["updates"],
                "scored": count,
                "brier": model["loss"] / count if count else None,
                "baseline_brier": model["reference_loss"] / count if count else None,
                "status": "frozen_reference" if model["rollback"] else "shadow_only",
                "rollback": model["rollback"],
                "last_window": model["last_window"],
            }
        )
    return result


def _window_trials(state, rows):
    """Independent restarts from the original weights, never from rejected weights."""
    origin = state["origin"]
    windows, remainder = divmod(len(rows) - origin, WINDOW)
    reports = []
    for index in range(windows):
        start = origin + index * WINDOW
        block = rows[start : start + WINDOW]
        trial = {"origin": 0, "processed": 0, "frozen": state["frozen"], "models": _fresh_models(state["frozen"])}
        _advance(trial, block)
        reports.append(
            {
                "start": block[0][0],
                "learn_through": block[LEARN - 1][0],
                "evaluate_from": block[LEARN][0],
                "end": block[-1][0],
                "scores": [
                    {
                        "horizon": m["horizon"],
                        **m["last_window"],
                        "gain": m["last_window"]["baseline_brier"] - m["last_window"]["brier"],
                    }
                    for m in trial["models"]
                ],
            }
        )
    decisions = []
    for i, base in enumerate(state["frozen"]["horizons"]):
        gains = [w["scores"][i]["gain"] for w in reports]
        wins = sum(g > 0 for g in gains)
        decisions.append(
            {
                "horizon": base["horizon"],
                "improved": wins,
                "windows": windows,
                "mean_gain": sum(gains) / windows if windows else None,
                "worst_gain": min(gains, default=None),
                "evidence": "insufficient"
                if windows < 3
                else "consistent"
                if wins == windows
                else "mixed"
                if wins
                else "no_improvement",
            }
        )
    return {
        "method": "frozen_restart_v1",
        "remaining": WINDOW - remainder,
        "windows": reports,
        "review": decisions,
        "deployment_allowed": False,
    }
