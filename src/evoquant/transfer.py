"""Leave-one-market-out research using one time cutoff and independent rule identities.

Selection consumes only peer-market training metrics, never the target market or its
future results. The target's own training is an explicitly separate comparator.
All outputs are simulation evidence, not market profitability or deployment approval.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, replace
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from statistics import median

from . import ENGINE_CONTRACT_VERSION
from .data import Snapshot
from .engine import Config, Strategy, run
from .market import FIELDS, MARKETS, MarketData, MarketProfileV2, load_market, load_profile, mechanism_fixtures
from .report import digest, encoded
from .research import LOOKBACKS
from .walkforward import stress_config


def _fingerprint(bars) -> tuple:
    """Exact scale- and date-invariant quote path. Does not prove statistical independence."""
    if not bars:
        return ()
    out = []
    previous = bars[0].open
    for b in bars:
        out.append((Fraction(b.open) / Fraction(previous), Fraction(b.close) / Fraction(b.open)))
        previous = b.close
    return tuple(out)


def _boundary(data: MarketData, cutoff: datetime, gap: int, test_sessions: int) -> tuple[int, int, int]:
    stamps = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in data.sessions]
    observed = sum(end < cutoff for _, end in stamps)
    first = next((i for i, (start, _) in enumerate(stamps) if start > cutoff), len(stamps))
    train_end = min(observed, first - gap)
    test_end = first + test_sessions
    if train_end < 41 or test_end > len(stamps):
        raise ValueError(f"{data.profile.market}: insufficient pre-cutoff or future test sessions")
    return train_end, first, test_end


def _segment(data: MarketData, start: int, stop: int, *, stress: bool = False):
    snap = Snapshot(
        data.snapshot.bars[start:stop],
        digest(encoded({"identity": data.snapshot.sha256, "start": start, "stop": stop})),
        b"",
    )
    policy = replace(data.execution, sessions=data.execution.sessions[start:stop])
    if stress:
        policy = replace(policy, buy_fee_bps=policy.buy_fee_bps * 2, sell_fee_bps=policy.sell_fee_bps * 2)
    policy.validate(len(snap.bars))
    return snap, policy


def _training_identity(data: MarketData, stop: int) -> str:
    """Bind only the known training prefix, not later target observations."""
    rows = []
    for b, limit, stamp in zip(
        data.snapshot.bars[:stop], data.execution.sessions[:stop], data.sessions[:stop], strict=True
    ):
        rows.append(
            [
                str(b.day),
                str(b.open),
                str(b.close),
                b.volume,
                b.tradable,
                limit.buy_allowed,
                limit.sell_allowed,
                str(limit.lower_price) if limit.lower_price is not None else None,
                str(limit.upper_price) if limit.upper_price is not None else None,
                list(stamp),
            ]
        )
    return digest(encoded({"profile_sha256": data.profile_sha256, "observations": rows}))


def _config(data: MarketData, initial_cash: str) -> Config:
    return replace(Config(), initial_cash=initial_cash, fee_fixed=data.profile.fixed_fee, fee_bps="0")


def _ok(metric: dict) -> bool:
    return not metric["risk_stopped"] and metric["fills"] > 0 and Decimal(metric["net_return"]) > 0


def _select(training: dict[str, dict[int, dict]]) -> int | None:
    if not training:
        return None
    good = [k for k in LOOKBACKS if all(_ok(rows[k]) for rows in training.values())]

    def rank(k):
        returns = [Decimal(rows[k]["net_return"]) for rows in training.values()]
        dds = [Decimal(rows[k]["max_drawdown"]) for rows in training.values()]
        return -median(returns), -min(returns), median(dds), k

    return min(good, key=rank, default=None)


def transfer_study(
    markets: dict[str, MarketData],
    *,
    cutoff: str,
    initial_cash: str = "1000000",
    gap: int = 1,
    test_sessions: int = 60,
) -> dict:
    if set(markets) != MARKETS or any(name != d.profile.market for name, d in markets.items()):
        raise ValueError("one explicit dataset per CN_A, US_EQUITY, HK_EQUITY and CRYPTO_SPOT required")
    if len({d.profile.source_kind for d in markets.values()}) != 1:
        raise ValueError("do not mix synthetic and user-declared source classes")
    if len({d.snapshot.sha256 for d in markets.values()}) != len(markets):
        raise ValueError("market snapshots must have distinct identities")
    if type(gap) is not int or not 1 <= gap <= 120 or type(test_sessions) is not int or not 41 <= test_sessions <= 250:
        raise ValueError("invalid cutoff gap or test length")
    ts = datetime.fromisoformat(cutoff)
    if not cutoff.endswith("Z") or ts.strftime("%Y-%m-%dT%H:%M:%SZ") != cutoff:
        raise ValueError("cutoff must be canonical UTC")
    names = sorted(markets)
    plan = {n: _boundary(markets[n], ts, gap, test_sessions) for n in names}
    seen = {}
    # Reject same scaled path even under a different market or date label.
    for name in names:
        data = markets[name]
        train_end, test_start, test_end = plan[name]
        ranges = (data.snapshot.bars, data.snapshot.bars[:train_end], data.snapshot.bars[test_start:test_end])
        for series in ranges:
            key = _fingerprint(series)
            previous = seen.get(key)
            if previous is not None and previous != name:
                raise ValueError("duplicate price path across markets")
            seen[key] = name
    configs = {n: _config(markets[n], initial_cash) for n in names}
    training = {}
    for name in names:
        data = markets[name]
        snap, policy = _segment(data, 0, plan[name][0])
        training[name] = {
            k: run(snap, configs[name], Strategy("trend", k), execution=policy)["metrics"] for k in LOOKBACKS
        }
    folds = []
    for target in names:
        # The target's own history is never in the peer selection.
        peers = {n: training[n] for n in names if n != target}
        selected = _select(peers)
        local = _select({target: training[target]})
        data = markets[target]
        train_end, start, end = plan[target]
        regimes = {}
        for scenario, cfg, stress in (
            ("base", configs[target], False),
            ("double_cost", stress_config(configs[target]), True),
        ):
            snap, policy = _segment(data, start, end, stress=stress)
            strategies = {
                "transferred": Strategy("trend", selected) if selected is not None else Strategy("cash"),
                "local_calibration": Strategy("trend", local) if local is not None else Strategy("cash"),
                "fixed_baseline": Strategy("trend", 20),
                "cash": Strategy("cash"),
            }
            metrics = {n: run(snap, cfg, s, execution=policy)["metrics"] for n, s in strategies.items()}

            def difference(a, b, values):
                return str(Decimal(values[a]["net_return"]) - Decimal(values[b]["net_return"]))

            regimes[scenario] = {
                "metrics": metrics,
                "transfer_minus_fixed": difference("transferred", "fixed_baseline", metrics),
                "transfer_minus_local": difference("transferred", "local_calibration", metrics),
            }
        gate = (
            "abstained"
            if selected is None
            else "passed_mechanism_gate"
            if all(
                _ok(v["metrics"]["transferred"])
                and Decimal(v["transfer_minus_fixed"]) >= 0
                and Decimal(v["transfer_minus_local"]) >= 0
                for v in regimes.values()
            )
            else "rejected_on_heldout"
        )
        folds.append(
            {
                "held_out_market": target,
                "peer_training_markets": sorted(peers),
                "peer_selected_lookback": selected,
                "local_selected_lookback": local,
                "transfer_abstained": selected is None,
                "transfer_gate": gate,
                "target_test_first": data.sessions[start][0],
                "target_test_last": data.sessions[end - 1][1],
                "test_identity": _segment(data, start, end)[0].sha256,
                "train_end_index": train_end,
                "test_start_index": start,
                "test_end_index": end,
                "regimes": regimes,
                "automatic_deployment": False,
            }
        )
    return {
        "schema": "evoquant.market-transfer/1",
        "engine_version": ENGINE_CONTRACT_VERSION,
        "source_kind": markets[names[0]].profile.source_kind,
        "cutoff": cutoff,
        "gap": gap,
        "test_sessions": test_sessions,
        "initial_cash_each_quote_currency": initial_cash,
        "profiles": {
            n: {
                "identity": markets[n].snapshot.sha256,
                "profile_sha256": markets[n].profile_sha256,
                "data_sha256": markets[n].data_sha256,
                "profile": asdict(markets[n].profile),
                "training_last_close": markets[n].sessions[plan[n][0] - 1][1],
                "training_identity": _training_identity(markets[n], plan[n][0]),
            }
            for n in names
        },
        "training": {n: {str(k): v for k, v in training[n].items()} for n in names},
        "folds": folds,
        "training_backtests": len(names) * len(LOOKBACKS),
        "test_backtests": len(folds) * 8,
        "statistical_approval": False,
        "gate_counts": {
            name: sum(f["transfer_gate"] == name for f in folds)
            for name in ("abstained", "rejected_on_heldout", "passed_mechanism_gate")
        },
        "automatic_deployment": False,
        "model_calls": 0,
        "model_tokens": 0,
        "warning": "Dimensionless returns per declared quote currency; not pooled raw currency P&L. "
        "Peer-only training and nonoverlapping time windows do not prove statistical independence "
        "or real-market profitability. Local calibration is a separate comparator.",
    }


def verify_transfer(markets: dict[str, MarketData], report: dict) -> bool:
    if report.get("schema") != "evoquant.market-transfer/1":
        return False
    return (
        transfer_study(
            markets,
            cutoff=report["cutoff"],
            initial_cash=report["initial_cash_each_quote_currency"],
            gap=report["gap"],
            test_sessions=report["test_sessions"],
        )
        == report
    )


def learn_transfer_training(markets: dict[str, MarketData], report: dict, db_path: Path) -> dict:
    """Explicit local CGK evidence import; replay first and record peer training only."""
    try:
        from agh_cgk import __version__ as cgk_version
        from agh_cgk.experiments import Design
        from agh_cgk.tasks import Fact, TaskLedger
    except ImportError as exc:
        raise ValueError("optional CGK runtime not installed; install .[cgk] for transfer learning") from exc

    if cgk_version != "1.2.0":
        raise ValueError("transfer journal requires tested CGK 1.2.0")
    if not verify_transfer(markets, report):
        raise ValueError("transfer report must reproduce before learning")
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise ValueError("transfer journal must be a regular local SQLite file")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger = TaskLedger(db_path)
    design = Design((("lookback", LOOKBACKS),))
    records = []
    for target in sorted(markets):
        peers = sorted(set(markets) - {target})
        descriptor = {
            "schema": "evoquant.peer-training/1",
            "engine_version": ENGINE_CONTRACT_VERSION,
            "training_metrics_sha256": digest(encoded({n: report["training"][n] for n in peers})),
            "held_out_market": target,
            "cutoff": report["cutoff"],
            "gap": report["gap"],
            "initial_cash_each_quote_currency": report["initial_cash_each_quote_currency"],
            "training_identities": {n: report["profiles"][n]["training_identity"] for n in peers},
            "lookbacks": list(LOOKBACKS),
        }
        identity = digest(encoded(descriptor))
        project = "evoquant:transfer:" + identity
        fact = Fact("transfer", "peer_training_identity", identity, "local-frozen-peer-training", 0)
        existing = ledger.recall(project, fact.subject, fact.relation, as_of=0)
        if existing is None:
            ledger.remember(project, fact)
        elif existing != fact:
            raise ValueError("CGK transfer fact conflicts with frozen training")
        new = 0

        def evaluate(case, peer_names=peers):
            nonlocal new
            new += 1
            return all(_ok(report["training"][n][str(case["lookback"])]) for n in peer_names)

        effects = ledger.experiment(
            project, "peer-parameter-screen", "peer-trend-v1", identity, design, evaluate, budget=4
        )
        if any(e.missing for e in effects):
            raise ValueError("incomplete peer training receipts")
        records.append(
            {
                "held_out_market": target,
                "peer_training_markets": peers,
                "training_identity": identity,
                "new_training_receipts": new,
                "expected_training_receipts": len(LOOKBACKS),
                "contrasts": [{**asdict(e), "direction": e.direction} for e in effects],
            }
        )
    return {
        "schema": "evoquant.transfer-learning/1",
        "cgk_version": cgk_version,
        "new_training_receipts": sum(r["new_training_receipts"] for r in records),
        "records": records,
        "model_calls": 0,
        "model_tokens": 0,
        "heldout_results_ingested": False,
        "automatic_deployment": False,
    }


def transfer_fixtures():
    """Distinct deliberate synthetic paths, not real exchange data or profitability evidence."""
    old = mechanism_fixtures(240)
    out = {}
    patterns = {
        "CN_A": (3, -2, 4, -3),
        "US_EQUITY": (2, -1, 1, -2),
        "HK_EQUITY": (-2, 3, -4, 2),
        "CRYPTO_SPOT": (5, -4, 3, -5),
    }
    quantities = {
        "CN_A": ("1", "200", "200", "5000", True),
        "US_EQUITY": ("1", "1", "1", "20000", False),
        "HK_EQUITY": ("500", "500", "500", "50000", False),
        "CRYPTO_SPOT": ("0.001", "0.01", "0.01", "10000", False),
    }
    for j, (name, (p, raw)) in enumerate(old.items()):
        vals = asdict(p)
        step, buy, sell, cap, exit_small = quantities[name]
        vals.update(
            {
                "schema": "evoquant.market-profile/2",
                "instrument": p.instrument + "-TRANSFER",
                "profile_id": "transfer-fixture-" + name,
                "quantity_step": step,
                "data_source": "distinct artificial transfer challenge paths",
                "rule_source": "illustrative mechanism rules only; not exchange verification",
            }
        )
        profile = MarketProfileV2(
            **vals,
            min_buy_quantity=buy,
            min_sell_quantity=sell,
            max_order_quantity=cap,
            allow_full_exit_below_minimum=exit_small,
        )
        reader = csv.DictReader(io.StringIO(raw.decode()))
        rows = [",".join(FIELDS)]
        price = Decimal(80 + 13 * j)
        for i, row in enumerate(reader):
            row["instrument"] = profile.instrument
            opening = price
            # Different frequency, magnitude and regime ordering by market.
            drift = patterns[name][(i // (18 + 3 * j)) % 4]
            closing = opening + Decimal(drift + (i % (3 + j) - 1)) / 10
            if closing <= 0:
                closing = Decimal(10)
            row["open"] = str(opening)
            row["close"] = str(closing)
            row["volume"] = str(100000 + i * (j + 1))
            if row["band_state"] == "bounded":
                row["lower_price"] = str(opening - 5)
                row["upper_price"] = str(opening + 5)
            rows.append(",".join(row[k] for k in FIELDS))
            price = closing
        out[name] = (profile, ("\n".join(rows) + "\n").encode())
    return out


def load_study(manifest: Path):
    if not manifest.is_file() or manifest.is_symlink() or manifest.stat().st_size > 64 * 1024:
        raise ValueError("study manifest must be regular local JSON <=64 KiB")
    obj = json.loads(manifest.read_bytes())
    if not isinstance(obj, dict) or set(obj) != {"schema", "cutoff", "gap", "test_sessions", "initial_cash", "markets"}:
        raise ValueError("invalid transfer manifest")
    if obj["schema"] != "evoquant.transfer-input/1" or set(obj["markets"]) != MARKETS:
        raise ValueError("invalid market manifest identity")
    root = manifest.parent.resolve()

    def contained(relative):
        p = Path(relative)
        if p.is_absolute() or ".." in p.parts:
            raise ValueError("study paths must be local relative paths")
        out = (root / p).resolve()
        if not out.is_relative_to(root):
            raise ValueError("study path escapes manifest directory")
        return out

    datasets = {}
    for name, spec in obj["markets"].items():
        if set(spec) != {"profile", "csv"}:
            raise ValueError("invalid market file declaration")
        datasets[name] = load_market(contained(spec["csv"]), load_profile(contained(spec["profile"])))
    return datasets, {k: obj[k] for k in ("cutoff", "gap", "test_sessions", "initial_cash")}
