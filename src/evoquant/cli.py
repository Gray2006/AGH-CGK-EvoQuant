"""Research interface with opt-in sample download."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .data import load, synthetic
from .engine import Config, Strategy
from .report import replay, write_run


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evoquant")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    actions = p.add_subparsers(dest="action", required=True)
    sync = actions.add_parser("server-sync", help="pull one read-only summary from a trusted SSH alias")
    sync.add_argument("--host", required=True)
    sync.add_argument("--out", type=Path, required=True)
    from .public_history import SOURCES

    public = actions.add_parser("public-history", help="explicit read-only public historical research")
    public.add_argument("--symbol", choices=tuple(SOURCES), required=True)
    public.add_argument("--workspace", type=Path, required=True)
    public.add_argument("--verify-local", action="store_true", help="rebuild stored research state offline")
    advisor = actions.add_parser("local-review", help="optional loopback financial review")
    advisor.add_argument("--input", type=Path, required=True)
    advisor.add_argument("--approve-local-model", action="store_true")
    qa = actions.add_parser("evidence-query", help="local evidence lookup")
    qa.add_argument("--input", type=Path, required=True)
    qa.add_argument("--question", required=True)
    service = actions.add_parser("shadow-service", help="local recurring simulated research")
    commands = service.add_subparsers(dest="operation", required=True)
    for operation in ("enable", "disable", "status", "tick", "run", "latest", "snapshot"):
        command = commands.add_parser(operation)
        command.add_argument("--workspace", type=Path, required=True)
        if operation == "snapshot":
            command.add_argument("--out", type=Path, required=True)
        if operation == "enable":
            command.add_argument("--input", type=Path, required=True)
            command.add_argument("--interval", type=int, default=300)
            command.add_argument("--budget", type=int, default=3)
    mobile = actions.add_parser("mobile-export", help="export the offline mobile viewer")
    mobile.add_argument("--out", type=Path, required=True)
    scanner = actions.add_parser("market-scan", help="point-in-time cross-sectional sector-aware A-share scan")
    from .market_scan import configure_parser as configure_market_scan

    configure_market_scan(scanner)
    from .market_rank_audit import configure_parser as configure_rank_audit

    configure_rank_audit(
        actions.add_parser("market-rank-audit", help="full cross-section heldout rankings before next-day labels")
    )
    from .ranked_cohort_replay import configure_parser as configure_ranked_cohort

    configure_ranked_cohort(
        actions.add_parser("ranked-cohort-replay", help="fixed T+1 opening-price proxy on causal rankings")
    )
    from .ashare_selection import configure_parser as configure_ashare

    configure_ashare(
        actions.add_parser("ashare-selection", help="sector concentration-aware and cost-gated mainboard selection")
    )
    from .ashare_execution_model import configure_parser as configure_ashare_execution

    configure_ashare_execution(
        actions.add_parser("ashare-execution-model", help="conditional fill and net return research")
    )
    from .market_batch_import import configure_parser as configure_market_batch

    configure_market_batch(
        actions.add_parser(
            "market-batch-import", help="local permission-declared historical batch audit and new archive creation"
        )
    )
    from .retrospective_mainboard import configure_parser as configure_retrospective

    configure_retrospective(
        actions.add_parser("retrospective-mainboard", help="explicit non-PIT public sample audit and fixed-rule replay")
    )
    from .retrospective_regimes import configure_parser as configure_regimes

    configure_regimes(
        actions.add_parser(
            "retrospective-regimes", help="fixed retrospective strategy family and separate new-year replay"
        )
    )
    from .research_dispatch import ACTIONS, CYCLE, PURE, STATEFUL

    for action in ACTIONS:
        finance = actions.add_parser(action, help="offline financial research")
        finance.add_argument("--input", type=Path, required=True)
        if action in PURE:
            out = finance.add_mutually_exclusive_group(required=True)
            out.add_argument("--out", type=Path)
            out.add_argument("--verify", type=Path)
        if action in STATEFUL:
            finance.add_argument("--db", type=Path, required=True)
        if action == CYCLE:
            finance.add_argument("--workspace", type=Path, required=True)
        if action in (CYCLE, "financial-shadow-lab"):
            finance.add_argument("--budget", type=int, choices=range(4), default=3)
        if action == "financial-shadow-monitor":
            finance.add_argument("--resume", action="store_true", help="explicitly resume after review")
        if action in (CYCLE, "financial-shadow-register", "financial-shadow-review"):
            finance.add_argument(
                "--strict-evidence", action="store_true", help="local exact economic path reuse audit; no deployment"
            )
        if action == "financial-shadow-register":
            finance.add_argument(
                "--business-calendar",
                type=Path,
                help="explicit reference-only UTC business-session audit, dedicated DB",
            )
            finance.add_argument(
                "--business-calendar-sha256", help="independently pinned SHA-256 of business calendar file"
            )
    for action in ("financial-memory-record", "financial-memory-feedback", "financial-memory-audit"):
        finance = actions.add_parser(action, help="local delayed feedback research")
        if action != "financial-memory-audit":
            finance.add_argument("--input", type=Path, required=True)
        finance.add_argument("--db", type=Path, required=True)
        if action == "financial-memory-record":
            finance.add_argument("--create", action="store_true")
        else:
            finance.add_argument("--as-of", required=True)
    company = actions.add_parser("company-analysis", help="point-in-time local company financial snapshot")
    company.add_argument("--input", type=Path, required=True)
    company.add_argument("--selection-context", type=Path)
    company.add_argument("--allocation-context", type=Path)
    company_output = company.add_mutually_exclusive_group(required=True)
    company_output.add_argument("--out", type=Path)
    company_output.add_argument("--verify", type=Path)
    for action in ("strategy-sleeve-allocation", "strategy-sleeve-evaluate"):
        sleeve = actions.add_parser(action, help="frozen diversified strategy sleeve allocation research")
        sleeve.add_argument("--plan", type=Path, required=True)
        if action == "strategy-sleeve-allocation":
            sleeve.add_argument("--policy", type=Path)
        else:
            sleeve.add_argument("--allocation", type=Path, required=True)
        output = sleeve.add_mutually_exclusive_group(required=True)
        output.add_argument("--out", type=Path)
        output.add_argument("--verify", type=Path)
    from .net_return_policy import configure_parser as configure_net_return

    configure_net_return(actions.add_parser("net-return-policy", help="fixed cost-aware rank and abstention research"))
    from .winrate_distillation import configure_parser as configure_distillation

    configure_distillation(
        actions.add_parser("winrate-distillation", help="purged teacher/student net-positive cohort research")
    )
    from .teacher_fusion import configure_parser as configure_fusion

    configure_fusion(actions.add_parser("multi-teacher-fusion", help="training-only teacher reliability fusion"))
    from .liquidity_flow import configure_audit, configure_replay

    configure_audit(
        actions.add_parser("liquidity-flow-audit", help="local fixed-period directional flow reconciliation")
    )
    configure_replay(actions.add_parser("liquidity-teacher-replay", help="frozen liquidity model execution replay"))
    from .multi_asset_relative import configure_audit as configure_multi_asset_audit
    from .multi_asset_relative import configure_parser as configure_multi_asset

    configure_multi_asset_audit(
        actions.add_parser("multi-asset-relative-audit", help="predeclared universe coverage without price scoring")
    )
    configure_multi_asset(
        actions.add_parser("multi-asset-relative-replay", help="frozen shared-capital multi-asset proxy replay")
    )
    from .persistent_portfolio import configure_parser as configure_persistent

    configure_persistent(
        actions.add_parser("persistent-portfolio", help="shared-cash T+1 research account with calibrated gating")
    )
    from .intraday_snapshot import configure_parser as configure_intraday

    configure_intraday(
        actions.add_parser("intraday-snapshot", help="validate intraday breadth without creating finalized daily bars")
    )
    from .snapshot_import import configure_parser as configure_snapshot_import

    configure_snapshot_import(
        actions.add_parser("snapshot-import", help="normalize an authorized local rt_k snapshot export")
    )
    from .market_archive import configure_parser as configure_archive

    configure_archive(actions.add_parser("market-archive", help="immutable daily market and sector source archive"))
    for action in ("online-init", "online-serve"):
        online = actions.add_parser(action, help="optional authenticated single-owner research gateway")
        online.add_argument("--workspace", type=Path, required=True)
        if action == "online-serve":
            online.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
            online.add_argument("--port", type=int, default=8765)
            online.add_argument("--tls-cert", type=Path)
            online.add_argument("--tls-key", type=Path)
            online.add_argument("--enable-sina", action="store_true", help="explicit opt-in public A-share minute data")
            online.add_argument("--session-calendar", type=Path, help="optional explicit local CN_A calendar JSON")
    for action in ("decision-study", "verify-decision-study", "decision-learn"):
        decision = actions.add_parser(action, help="causal trade/cash/target-duration research, simulated only")
        decision.add_argument("--csv", type=Path)
        decision.add_argument("--profile", type=Path)
        if action == "decision-study":
            decision.add_argument("--out", type=Path, required=True)
            decision.add_argument("--min-train", type=int, default=80)
            decision.add_argument("--test-size", type=int, default=40)
            decision.add_argument("--gap", type=int, default=1)
        else:
            decision.add_argument("--report", type=Path, required=True)
        if action == "decision-learn":
            decision.add_argument("--db", type=Path, required=True)
            decision.add_argument("--budget", type=int, default=72)
    for name in ("demo", "backtest"):
        sub = actions.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        sub.add_argument("--lookback", type=int, default=20)
        sub.add_argument("--initial-cash", default="10000")
        sub.add_argument("--fee-fixed", default="1")
        sub.add_argument("--fee-bps", default="5")
        sub.add_argument("--slippage-bps", default="10")
        sub.add_argument("--max-allocation", default="0.90")
        sub.add_argument("--max-drawdown", default="0.20")
        sub.add_argument("--max-volume-fraction", default="0.01")
        if name == "demo":
            sub.add_argument("--offline", action="store_true", help="demo never accesses a network")
        else:
            sub.add_argument("--csv", type=Path, required=True)
    actions.add_parser("replay").add_argument("manifest", type=Path)
    study = actions.add_parser("research", help="opt-in CGK experiment, offline only")
    study.add_argument("--db", type=Path, required=True)
    study.add_argument("--csv", type=Path)
    study.add_argument("--budget", type=int, default=4)
    check = actions.add_parser("validate", help="frozen CGK window review and degradation checks")
    check.add_argument("--db", type=Path, required=True)
    check.add_argument("--demo-fixture", action="store_true")
    check.add_argument("--study-csv", type=Path)
    check.add_argument("--review-csv", type=Path)
    check.add_argument("--monitor-csv", type=Path)
    check.add_argument("--window-size", type=int, default=60)
    check.add_argument("--budget-windows", type=int, default=24)
    check.add_argument("--audit-existing", action="store_true", help="recompute cached window metrics")
    rolling = actions.add_parser("walkforward", help="chronological rolling research and doubled cost stress")
    rolling.add_argument("--csv", type=Path)
    rolling.add_argument("--out", type=Path, required=True)
    rolling.add_argument("--min-train", type=int, default=100)
    rolling.add_argument("--test-size", type=int, default=60)
    rolling.add_argument("--gap", type=int, default=1)
    rollcheck = actions.add_parser("verify-walkforward", help="recompute an existing frozen rolling report")
    rollcheck.add_argument("report", type=Path)
    rollcheck.add_argument("--csv", type=Path)
    marketdemo = actions.add_parser("market-demo", help="four illustrative market rule simulations")
    marketdemo.add_argument("--out", type=Path, required=True)
    marketdemo.add_argument("--sessions", type=int, default=60)
    market = actions.add_parser("market-backtest", help="offline declared-profile market simulation")
    market.add_argument("--profile", type=Path, required=True)
    market.add_argument("--csv", type=Path, required=True)
    market.add_argument("--out", type=Path, required=True)
    market.add_argument("--lookback", type=int, default=20)
    market.add_argument("--strategy", choices=("cash", "hold", "trend", "buffered"), default="trend")
    market.add_argument("--initial-cash", default="10000")
    market.add_argument("--slippage-bps", default="10")
    market.add_argument("--max-allocation", default="0.90")
    market.add_argument("--max-drawdown", default="0.20")
    market.add_argument("--max-volume-fraction", default="0.01")
    marketcheck = actions.add_parser("verify-market", help="recompute an exact market simulation report")
    marketcheck.add_argument("report", type=Path)
    marketcheck.add_argument("--profile", type=Path, required=True)
    marketcheck.add_argument("--csv", type=Path, required=True)
    mr = actions.add_parser("market-walkforward", help="market-bound rolling study")
    mr.add_argument("--profile", type=Path, required=True)
    mr.add_argument("--csv", type=Path, required=True)
    mr.add_argument("--out", type=Path, required=True)
    mr.add_argument("--min-train", type=int, default=100)
    mr.add_argument("--test-size", type=int, default=60)
    mr.add_argument("--gap", type=int, default=1)
    mr.add_argument("--initial-cash", default="10000")
    mv = actions.add_parser("verify-market-walkforward")
    mv.add_argument("report", type=Path)
    mv.add_argument("--profile", type=Path, required=True)
    mv.add_argument("--csv", type=Path, required=True)
    transferdemo = actions.add_parser("transfer-demo", help="four distinct synthetic market paths")
    transferdemo.add_argument("--out", type=Path, required=True)
    transfer = actions.add_parser("transfer-study", help="peer-only leave-one-market-out research")
    transfer.add_argument("--manifest", type=Path, required=True)
    transfer.add_argument("--out", type=Path, required=True)
    transfercheck = actions.add_parser("verify-transfer")
    transfercheck.add_argument("report", type=Path)
    transfercheck.add_argument("--manifest", type=Path, required=True)
    tl = actions.add_parser("transfer-learn", help="explicit CGK peer-training evidence import")
    tl.add_argument("--manifest", type=Path, required=True)
    tl.add_argument("--report", type=Path, required=True)
    tl.add_argument("--db", type=Path, required=True)
    sample = actions.add_parser("history-sample", help="download pinned historical AAPL sample on cache miss")
    sample.add_argument("--cache", type=Path, required=True)
    sample.add_argument("--offline", action="store_true")
    history = actions.add_parser("history-import", help="cache authorized daily OHLCV history")
    history.add_argument("--csv", type=Path, required=True)
    history.add_argument("--profile", type=Path, required=True)
    history.add_argument("--source", required=True)
    history.add_argument("--as-of", required=True)
    history.add_argument("--cache", type=Path, required=True)
    verify = actions.add_parser("verify-history")
    verify.add_argument("folder", type=Path)
    verify.add_argument("--calendar", type=Path, help="independent full session list CSV")
    paper_init = actions.add_parser("paper-init", help="create a local simulated account, never overwrite")
    paper_init.add_argument("--db", type=Path, required=True)
    paper_init.add_argument("--currency", required=True)
    paper_init.add_argument("--cash", type=int, required=True, help="initial cash in minor units")
    paper_init.add_argument("--kind", choices=("paper", "a_share"), default="paper")
    paper_apply = actions.add_parser("paper-apply", help="atomically apply simulated JSONL events")
    paper_apply.add_argument("--db", type=Path, required=True)
    paper_apply.add_argument("--events", type=Path, required=True)
    paper_status = actions.add_parser("paper-status", help="replay and verify the simulated account")
    paper_status.add_argument("--db", type=Path, required=True)
    history_paper = actions.add_parser("paper-history", help="reconcile frozen history and resume a bound simulation")
    history_paper.add_argument("--folder", type=Path, required=True)
    history_paper.add_argument("--db", type=Path, required=True)
    history_paper.add_argument("--calendar", type=Path)
    history_creation = history_paper.add_mutually_exclusive_group()
    history_creation.add_argument("--create", action="store_true", help="allow creation or resume (legacy)")
    history_creation.add_argument(
        "--create-only", action="store_true", help="require a new, exclusively created account"
    )
    history_paper.add_argument("--max-sessions", type=int, default=128, help="0 verifies without appending")
    history_paper.add_argument("--strategy", choices=("cash", "hold", "trend", "buffered"), default="trend")
    history_paper.add_argument("--lookback", type=int, default=20)
    history_paper.add_argument("--initial-cash", default="10000")
    history_paper.add_argument("--slippage-bps", default="10")
    history_paper.add_argument("--max-allocation", default="0.90")
    history_paper.add_argument("--max-drawdown", default="0.20")
    history_paper.add_argument("--max-volume-fraction", default="0.01")
    live_init = actions.add_parser("live-init", help="create a dedicated local quote cache")
    live_init.add_argument("--db", type=Path, required=True)
    live_poll = actions.add_parser("live-poll", help="explicit read-only OKX spot ticker fetch")
    live_poll.add_argument("--db", type=Path, required=True)
    live_poll.add_argument("--instrument", default="BTC-USDT")
    live_poll.add_argument("--create", action="store_true")
    live_poll.add_argument("--count", type=int, default=1)
    live_poll.add_argument("--interval", type=float, default=5)
    live_status = actions.add_parser("live-status", help="inspect current age and cached source health without network")
    live_status.add_argument("--db", type=Path, required=True)
    live_status.add_argument("--provider", default="okx")
    live_status.add_argument("--market", default="CRYPTO_SPOT")
    live_status.add_argument("--instrument", default="BTC-USDT")
    live_import = actions.add_parser("live-import", help="import one authorized normalized local quote")
    live_import.add_argument("--db", type=Path, required=True)
    live_import.add_argument("--input", type=Path, required=True)
    live_import.add_argument("--create", action="store_true")
    live_batch = actions.add_parser("live-import-batch", help="atomically import authorized local quote batch")
    live_batch.add_argument("--db", type=Path, required=True)
    live_batch.add_argument("--input", type=Path, required=True)
    live_batch.add_argument("--create", action="store_true")
    for action, spec_name in (
        ("strategy-backtest", "--spec"),
        ("strategy-study", "--grid"),
        ("strategy-family", "--catalog"),
    ):
        strategy_parser = actions.add_parser(action, help="bounded causal expression research; simulated only")
        strategy_parser.add_argument(spec_name, type=Path, required=True)
        strategy_parser.add_argument("--csv", type=Path)
        strategy_parser.add_argument("--profile", type=Path)
        strategy_parser.add_argument("--out", type=Path, required=True)
        for field in Config.__dataclass_fields__:
            strategy_parser.add_argument("--" + field.replace("_", "-"), default=getattr(Config(), field))
        if action in {"strategy-study", "strategy-family"}:
            strategy_parser.add_argument("--min-train", type=int, default=80)
            strategy_parser.add_argument("--test-size", type=int, default=60)
            strategy_parser.add_argument("--gap", type=int, default=1)
            if action == "strategy-study":
                strategy_parser.add_argument(
                    "--robust", action="store_true", help="require interior parameter plateaus"
                )
    strategy_check = actions.add_parser("verify-strategy", help="recompute an exact expression research report")
    strategy_check.add_argument("report", type=Path)
    strategy_check.add_argument("--csv", type=Path)
    strategy_check.add_argument("--profile", type=Path)
    factor_learn = actions.add_parser("factor-learn", help="explicit CGK training-only receipts")
    factor_learn.add_argument("report", type=Path)
    factor_learn.add_argument("--csv", type=Path)
    factor_learn.add_argument("--profile", type=Path)
    factor_learn.add_argument("--db", type=Path, required=True)
    factor_learn.add_argument("--budget", type=int, default=32)
    external = actions.add_parser("external-validate", help="fixed independent external episode validation")
    external.add_argument("--manifest", type=Path, required=True)
    external.add_argument("--out", type=Path, required=True)
    external_verify = actions.add_parser("verify-external", help="recompute external validation")
    external_verify.add_argument("report", type=Path)
    external_verify.add_argument("--manifest", type=Path, required=True)
    external_demo = actions.add_parser("external-demo", help="create artificial descriptive validation example")
    external_demo.add_argument("--out", type=Path, required=True)
    for action in ("external-commit", "external-first-result", "verify-external-commitment"):
        reg = actions.add_parser(action, help="freeze external panel before first result")
        reg.add_argument("--manifest", type=Path, required=True)
        reg.add_argument("--commit-db", type=Path, required=True)
        if action != "external-commit":
            reg.add_argument("--commitment", required=True)
        if action == "external-first-result":
            reg.add_argument("--out", type=Path)
    for action in (
        "factor-explore",
        "factor-review",
        "verify-factor-review",
        "factor-review-register",
        "factor-review-first",
        "verify-factor-review-commitment",
    ):
        exp = actions.add_parser(action, help="CGK training-only active experiment and independent fixed review")
        exp.add_argument("--catalog", type=Path, required=True)
        exp.add_argument("--db", type=Path, required=True)
        exp.add_argument("--csv", type=Path)
        exp.add_argument("--profile", type=Path)
        for field in Config.__dataclass_fields__:
            exp.add_argument("--" + field.replace("_", "-"), default=getattr(Config(), field))
        if action == "factor-explore":
            exp.add_argument("--budget", type=int, default=4)
            exp.add_argument("--seal", action="store_true")
            exp.add_argument("--audit", action="store_true")
        else:
            exp.add_argument("--manifest", type=Path, required=True)
            if action in {"factor-review", "verify-factor-review"}:
                exp.add_argument("--out" if action == "factor-review" else "--report", type=Path, required=True)
            else:
                exp.add_argument("--commit-db", type=Path, required=True)
                if action != "factor-review-register":
                    exp.add_argument("--commitment", required=True)
                if action == "factor-review-first":
                    exp.add_argument("--out", type=Path)
    for action in ("portfolio-demo", "portfolio-run", "portfolio-study", "verify-portfolio", "verify-portfolio-study"):
        portfolio = actions.add_parser(action, help="offline synchronized portfolio configuration and study")
        if action == "portfolio-demo":
            portfolio.add_argument("--out", type=Path, required=True)
        else:
            portfolio.add_argument("--manifest", type=Path, required=True)
            if action in {"portfolio-study", "verify-portfolio-study"}:
                portfolio.add_argument("--study", type=Path)
            portfolio.add_argument("--report" if action.startswith("verify-") else "--out", type=Path, required=True)
    for action in ("factor-mine", "verify-mining"):
        mining = actions.add_parser(action, help="bounded symbolic factor grammar mining on training only")
        mining.add_argument("--csv", type=Path)
        mining.add_argument("--profile", type=Path)
        if action == "factor-mine":
            mining.add_argument("--catalog", type=Path, required=True)
            mining.add_argument("--out", type=Path, required=True)
            for field in Config.__dataclass_fields__:
                mining.add_argument("--" + field.replace("_", "-"), default=getattr(Config(), field))
        else:
            mining.add_argument("--report", type=Path, required=True)
    for action in (
        "portfolio-compose-demo",
        "portfolio-compose",
        "portfolio-compose-run",
        "verify-composed-portfolio",
        "portfolio-compose-status",
    ):
        cp = actions.add_parser(action, help="frozen mining-to-portfolio and single first result")
        if action == "portfolio-compose-demo":
            cp.add_argument("--out", type=Path, required=True)
        elif action == "portfolio-compose":
            cp.add_argument("--plan", type=Path, required=True)
            cp.add_argument("--out", type=Path, required=True)
        else:
            cp.add_argument("--bundle", type=Path, required=True)
            if action != "portfolio-compose-status":
                cp.add_argument("--commitment", required=True)
    for action in ("swap-demo", "swap-research", "verify-swap", "swap-learn"):
        swap = actions.add_parser(action, help="offline linear contracts, no broker")
        if action != "swap-demo":
            swap.add_argument("--manifest", type=Path, required=True)
        if action in {"swap-demo", "swap-research"}:
            swap.add_argument("--out", type=Path, required=True)
        else:
            swap.add_argument("--report", type=Path, required=True)
        if action == "swap-learn":
            swap.add_argument("--db", type=Path, required=True)
            swap.add_argument("--budget", type=int, default=3)
    for action in ("vps-reference-demo", "vps-spot-study", "verify-vps-spot", "vps-fill-audit", "verify-vps-audit"):
        sub = actions.add_parser(action, help="offline VPS reference and local fill attribution")
        if action in {"vps-spot-study", "verify-vps-spot"}:
            sub.add_argument("--history", type=Path, required=True)
            sub.add_argument("--plan", type=Path, required=True)
            sub.add_argument("--receipt", type=Path)
            sub.add_argument("--capture-dir", type=Path)
        elif action in {"vps-fill-audit", "verify-vps-audit"}:
            sub.add_argument("--fills", type=Path, required=True)
            sub.add_argument("--contracts", type=Path, required=True)
            sub.add_argument("--provenance", type=Path)
            sub.add_argument("--initial-equity", type=float)
        sub.add_argument("--report" if action.startswith("verify-") else "--out", type=Path, required=True)
    for action in ("vps-batch-create", "vps-batch-run", "vps-batch-status", "vps-batch-export"):
        batch = actions.add_parser(action, help="bounded resumable local VPS batch")
        batch.add_argument("--db", type=Path, required=True)
        if action == "vps-batch-create":
            batch.add_argument("--manifest", type=Path, required=True)
        elif action == "vps-batch-run":
            batch.add_argument("--max-tasks", type=int, default=1)
        elif action == "vps-batch-export":
            batch.add_argument("--task", required=True)
            batch.add_argument("--out", type=Path, required=True)
    for action in ("swap-window-demo", "swap-window-study", "verify-swap-window"):
        sub = actions.add_parser(action, help="frozen multiwindow swap research")
        if action != "swap-window-demo":
            sub.add_argument("--manifest", type=Path, required=True)
            sub.add_argument("--plan", type=Path, required=True)
        sub.add_argument("--report" if action.startswith("verify-") else "--out", type=Path, required=True)
    exit_code = 0
    try:
        args = p.parse_args(argv)
        if args.action == "server-sync":
            from .research_brief import sync_summary

            print(json.dumps(sync_summary(args.host, args.out)))
            return 0
        if args.action == "public-history":
            from .public_history import refresh, verify

            operation = verify if args.verify_local else refresh
            print(json.dumps(operation(args.workspace, args.symbol)))
            return 0
        if args.action == "local-review":
            from .financial_cognition import read
            from .local_advisor import review

            print(json.dumps(review(read(args.input), approved=args.approve_local_model), ensure_ascii=False))
            return 0
        if args.action == "evidence-query":
            from .financial_cognition import read
            from .research_brief import answer

            print(json.dumps(answer(read(args.input), args.question), ensure_ascii=False))
            return 0
        if args.action == "shadow-service":
            from . import shadow_service as service_api

            if args.operation == "snapshot":
                from .research_brief import publish_summary

                print(json.dumps(publish_summary(args.workspace, args.out)))
                return 0
            if args.operation == "run":
                import logging
                import signal

                logging.basicConfig(level=logging.INFO)
                worker = service_api.Worker(args.workspace)
                signal.signal(signal.SIGTERM, lambda *_: worker.close())
                try:
                    worker.run()
                except KeyboardInterrupt:
                    worker.close()
                return 0
            if args.operation == "enable":
                result = service_api.enable(args.workspace, args.input, args.interval, args.budget)
            else:
                result = getattr(service_api, args.operation)(args.workspace)
            print(json.dumps(result, ensure_ascii=False))
            return 1 if args.operation == "tick" and result.get("status") == "retry" else 0
        if args.action in {"online-init", "online-serve"}:
            from .online import create_app, initialize

            if args.action == "online-init":
                initialize(args.workspace)
                print("CREATED: private workspace; read owner.token locally, never share the token")
            else:
                if not 1024 <= args.port <= 65535:
                    raise ValueError("port must be 1024..65535")
                if bool(args.tls_cert) != bool(args.tls_key) or (args.host == "0.0.0.0" and not args.tls_cert):
                    raise ValueError("network exposure requires explicit TLS certificate and key")
                try:
                    import uvicorn

                    from .session_clock import SessionClock

                    calendar = SessionClock.from_path(args.session_calendar) if args.session_calendar else None
                    app = create_app(args.workspace, enable_sina=args.enable_sina, session_calendar=calendar)
                except ImportError as exc:
                    raise ValueError("install optional .[online] to run the gateway") from exc
                uvicorn.run(
                    app,
                    host=args.host,
                    port=args.port,
                    ssl_certfile=str(args.tls_cert) if args.tls_cert else None,
                    ssl_keyfile=str(args.tls_key) if args.tls_key else None,
                    access_log=False,
                    limit_concurrency=24,
                )
            return 0
        if args.action in {"decision-study", "verify-decision-study", "decision-learn"}:
            from .decision_learning import decision_study, learn_training, verify_study
            from .market import load_market, load_profile
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            market = None
            config = Config()
            if args.profile:
                if not args.csv:
                    raise ValueError("market profile requires CSV")
                market = load_market(args.csv, load_profile(args.profile))
                snapshot = market.snapshot
                config = Config(fee_fixed=market.profile.fixed_fee, fee_bps="0")
                source = "market_profile"
            elif args.csv:
                snapshot, source = load(args.csv), "user_csv"
            else:
                snapshot, source = synthetic(), "synthetic"
            if args.action == "decision-study":
                report = decision_study(
                    snapshot,
                    config=config,
                    source=source,
                    market=market,
                    min_train=args.min_train,
                    test_size=args.test_size,
                    gap=args.gap,
                )
                write_report(args.out, report)
                result = {
                    "status": report["status"],
                    "passed_folds": report["passed_folds"],
                    "folds": len(report["folds"]),
                }
            else:
                report = read_object(args.report, REPORT_LIMIT)
                if args.action == "verify-decision-study":
                    if not verify_study(snapshot, report, market=market):
                        raise ValueError("decision study recomputation differs")
                    result = {"status": "VERIFIED"}
                else:
                    result = learn_training(snapshot, report, args.db, market=market, budget=args.budget)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.action == "mobile-export":
            from .mobile import export_mobile

            export_mobile(args.out)
            print("EXPORTED MOBILE VIEWER (static files only)")
            return 0
        if args.action == "market-archive":
            from .market_archive import run_cli

            run_cli(args)
            return 0
        if args.action == "market-rank-audit":
            from .market_rank_audit import run_cli

            run_cli(args)
            return 0
        if args.action == "ranked-cohort-replay":
            from .ranked_cohort_replay import run_cli

            run_cli(args)
            return 0
        if args.action == "ashare-selection":
            from .ashare_selection import run_cli

            run_cli(args)
            return 0
        if args.action == "ashare-execution-model":
            from .ashare_execution_model import run_cli

            run_cli(args)
            return 0
        if args.action == "market-batch-import":
            from .market_batch_import import run_cli

            run_cli(args)
            return 0
        if args.action == "retrospective-mainboard":
            from .retrospective_mainboard import run_cli

            run_cli(args)
            return 0
        if args.action == "retrospective-regimes":
            from .retrospective_regimes import run_cli

            run_cli(args)
            return 0
        if args.action in ("strategy-sleeve-allocation", "strategy-sleeve-evaluate"):
            from .strategy_research import REPORT_LIMIT, read_object, write_report
            from .strategy_sleeve_allocation import allocate, evaluate, verify, verify_evaluation

            if args.action == "strategy-sleeve-allocation":
                if args.verify:
                    if not verify(args.plan, read_object(args.verify, REPORT_LIMIT)):
                        raise ValueError("allocation does not reproduce")
                    print("VERIFIED")
                else:
                    write_report(
                        args.out, allocate(args.plan, read_object(args.policy, 65536) if args.policy else None)
                    )
            else:
                allocation = read_object(args.allocation, REPORT_LIMIT)
                if args.verify:
                    if not verify_evaluation(args.plan, allocation, read_object(args.verify, REPORT_LIMIT)):
                        raise ValueError("evaluation does not reproduce")
                    print("VERIFIED")
                else:
                    write_report(args.out, evaluate(args.plan, allocation))
            return 0
        from .research_dispatch import ACTIONS, PURE, dispatch

        if args.action in ACTIONS:
            from .financial_cognition import read
            from .report import encoded

            if getattr(args, "business_calendar", None) or getattr(args, "business_calendar_sha256", None):
                if not (args.strict_evidence and args.business_calendar and args.business_calendar_sha256):
                    raise ValueError("business calendar requires strict evidence, calendar file and pinned SHA-256")
                from .shadow_calendar import register_reference

                result = register_reference(
                    read(args.input), args.business_calendar, args.business_calendar_sha256, args.db
                )
                print(json.dumps(result, ensure_ascii=False, sort_keys=True))
                return 0
            result = dispatch(
                args.action,
                read(args.input),
                workspace=getattr(args, "workspace", None),
                db=getattr(args, "db", None),
                budget=getattr(args, "budget", 3),
                resume=getattr(args, "resume", False),
                strict_evidence=getattr(args, "strict_evidence", False),
            )
            if args.action not in PURE:
                # New strict receipts have canonical console key ordering
                # across initial INSERT and later JSON-loaded idempotent replay.
                # Preserve the ordinary legacy console output when not opted in.
                print(json.dumps(result, ensure_ascii=False, sort_keys=getattr(args, "strict_evidence", False)))
                return 0
            else:
                report = encoded(result)
                if args.verify:
                    if (
                        args.verify.is_symlink()
                        or not args.verify.is_file()
                        or args.verify.stat().st_size > 4 << 20
                        or args.verify.read_bytes() != report
                    ):
                        raise ValueError("financial cognition report mismatch")
                    print("VERIFIED")
                else:
                    with args.out.open("xb") as file:
                        file.write(report)
                return 0
        if args.action in ("financial-memory-record", "financial-memory-feedback", "financial-memory-audit"):
            from .financial_cognition import Memory, read

            memory = (
                Memory.create(args.db) if args.action == "financial-memory-record" and args.create else Memory(args.db)
            )
            if args.action == "financial-memory-record":
                result = {"receipt_id": memory.remember(read(args.input))}
            elif args.action == "financial-memory-feedback":
                result = memory.feedback(read(args.input), as_of=args.as_of)
            else:
                result = memory.audit(as_of=args.as_of)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if args.action == "company-analysis":
            from .company_analysis import analyze_company_file, research_context
            from .report import encoded

            report = analyze_company_file(args.input)
            if args.selection_context or args.allocation_context:
                report["research_context"] = research_context(report, args.selection_context, args.allocation_context)
            raw = encoded(report)
            if args.verify:
                if (
                    args.verify.is_symlink()
                    or not args.verify.is_file()
                    or args.verify.stat().st_size > 1 << 20
                    or args.verify.read_bytes() != raw
                ):
                    raise ValueError("company analysis report mismatch")
                print("VERIFIED")
            else:
                with args.out.open("xb") as file:
                    file.write(raw)
            return 0
        if args.action == "net-return-policy":
            from .net_return_policy import run_cli

            run_cli(args)
            return 0
        if args.action == "winrate-distillation":
            from .winrate_distillation import run_cli

            run_cli(args)
            return 0
        if args.action == "multi-teacher-fusion":
            from .teacher_fusion import run_cli

            run_cli(args)
            return 0
        if args.action in ("liquidity-flow-audit", "liquidity-teacher-replay"):
            from .liquidity_flow import run_cli

            run_cli(args)
            return 0
        if args.action in ("multi-asset-relative-audit", "multi-asset-relative-replay"):
            from .multi_asset_relative import run_cli

            run_cli(args)
            return 0
        if args.action == "persistent-portfolio":
            from .persistent_portfolio import run_cli

            run_cli(args)
            return 0
        if args.action == "intraday-snapshot":
            from .intraday_snapshot import run_cli

            run_cli(args)
            return 0
        if args.action == "snapshot-import":
            from .snapshot_import import run_cli

            run_cli(args)
            return 0
        if args.action == "market-scan":
            from .market_scan import run_cli

            run_cli(args)
            return 0
        if args.action in {"vps-batch-create", "vps-batch-run", "vps-batch-status", "vps-batch-export"}:
            from .vps_batch import batch_status, create_batch, export_result, run_batch

            if args.action == "vps-batch-create":
                result = create_batch(args.manifest, args.db)
            elif args.action == "vps-batch-run":
                result = run_batch(args.db, args.max_tasks)
            elif args.action == "vps-batch-export":
                result = export_result(args.db, args.task, args.out)
            else:
                result = batch_status(args.db)
        elif args.action in {"swap-window-demo", "swap-window-study", "verify-swap-window"}:
            from .swap_windows import run, write_demo

            if args.action == "swap-window-demo":
                result = write_demo(args.out)
            else:
                verify = args.action == "verify-swap-window"
                result = run(args.manifest, args.plan, args.report if verify else args.out, verify=verify)
        elif args.action in {
            "vps-reference-demo",
            "vps-spot-study",
            "verify-vps-spot",
            "vps-fill-audit",
            "verify-vps-audit",
        }:
            from .vps_bridge import demo, run_audit, run_spot

            verify = args.action.startswith("verify-")
            if args.action == "vps-reference-demo":
                result = demo(args.out)
            elif args.action in {"vps-spot-study", "verify-vps-spot"}:
                result = run_spot(
                    args.history,
                    args.plan,
                    args.report if verify else args.out,
                    receipt=args.receipt,
                    capture_dir=args.capture_dir,
                    verify=verify,
                )
            else:
                result = run_audit(
                    args.fills,
                    args.contracts,
                    args.report if verify else args.out,
                    provenance=args.provenance,
                    initial_equity=args.initial_equity,
                    verify=verify,
                )
        elif args.action in {"swap-demo", "swap-research", "verify-swap", "swap-learn"}:
            from .derivatives import demo, run_file, verify_file

            if args.action == "swap-demo":
                demo(args.out)
                result = {"status": "CREATED_ARTIFICIAL_SWAP_FIXTURE", "manifest": str(args.out)}
            elif args.action == "swap-research":
                report = run_file(args.manifest, args.out)
                result = {"status": "OFFLINE_RESEARCH", "selection": report["selection"], "report": str(args.out)}
            elif args.action == "verify-swap":
                result = verify_file(args.manifest, args.report)
            else:
                from .derivatives_learning import learn

                result = learn(args.manifest, args.report, args.db, args.budget)
        elif args.action in {
            "portfolio-compose-demo",
            "portfolio-compose",
            "portfolio-compose-run",
            "verify-composed-portfolio",
            "portfolio-compose-status",
        }:
            from .portfolio_compose import (
                commitment_status,
                compose,
                run_committed,
                verify_committed,
                write_compose_demo,
            )

            if args.action == "portfolio-compose-demo":
                result = {"status": "CREATED_ARTIFICIAL_COMPOSITION_PLAN", "plan": str(write_compose_demo(args.out))}
            elif args.action == "portfolio-compose":
                result = compose(args.plan, args.out)
            elif args.action == "portfolio-compose-status":
                result = commitment_status(args.bundle)
            elif args.action == "portfolio-compose-run":
                receipt = run_committed(args.bundle, args.commitment)
                result = {k: v for k, v in receipt.items() if k != "report"}
            else:
                if not verify_committed(args.bundle, args.commitment):
                    raise ValueError("composed portfolio first result differs")
                result = {"status": "VERIFIED", "commitment_sha256": args.commitment}
        elif args.action in {
            "portfolio-demo",
            "portfolio-run",
            "portfolio-study",
            "verify-portfolio",
            "verify-portfolio-study",
        }:
            from .portfolio import default_study, portfolio_report, portfolio_study, write_demo
            from .portfolio_integrity import CONTRACT, LEGACY_CONTRACT, report_contract
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            if args.action == "portfolio-demo":
                manifest = write_demo(args.out)
                result = {"status": "CREATED_ARTIFICIAL_FIXTURE", "manifest": str(manifest)}
            else:
                is_study = args.action in {"portfolio-study", "verify-portfolio-study"}
                prior = read_object(args.report, REPORT_LIMIT) if args.action.startswith("verify-") else None
                contract = report_contract(prior) if prior is not None else CONTRACT
                report = (
                    portfolio_study(
                        args.manifest, read_object(args.study) if args.study else default_study(), contract=contract
                    )
                    if is_study
                    else portfolio_report(args.manifest, contract=contract)
                )
                if prior is not None:
                    if report != prior:
                        raise ValueError("portfolio report recomputation differs")
                    result = {"status": "VERIFIED", "schema": report["schema"], "research_contract": contract}
                    if contract == LEGACY_CONTRACT:
                        result["legacy_notice"] = (
                            "exact historical replay only; enhanced economic-path gate not applied"
                        )
                else:
                    write_report(args.out, report)
                    result = {"status": "SIMULATED", "schema": report["schema"], "research_contract": contract}
        elif args.action in {"factor-mine", "verify-mining"}:
            from dataclasses import replace

            from .factor_mining import mine, verify_mining
            from .market import load_market, load_profile
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            if args.profile and not args.csv:
                raise ValueError("market profile needs matching local training CSV")
            market = load_market(args.csv, load_profile(args.profile)) if args.profile else None
            snapshot = market.snapshot if market else load(args.csv) if args.csv else synthetic()
            source = "market_profile" if market else "user_csv" if args.csv else "synthetic"
            if args.action == "factor-mine":
                config = Config(**{name: getattr(args, name) for name in Config.__dataclass_fields__})
                if market:
                    if args.fee_fixed != Config().fee_fixed or args.fee_bps != Config().fee_bps:
                        raise ValueError("market fees come from the declared profile")
                    config = replace(config, fee_fixed=market.profile.fixed_fee, fee_bps="0")
                report = mine(snapshot, read_object(args.catalog), config, source=source, market=market)
                write_report(args.out, report)
                result = {"status": "SIMULATED", "schema": report["schema"]}
            else:
                report = read_object(args.report, REPORT_LIMIT)
                if report.get("source") != source or not verify_mining(snapshot, report, market=market):
                    raise ValueError("mining report recomputation differs")
                result = {"status": "VERIFIED", "schema": report["schema"]}
        elif args.action in {"external-commit", "external-first-result", "verify-external-commitment"}:
            from .external_commitment import create_commitment, evaluate_commitment, verify_commitment
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            if args.action == "external-commit":
                result = create_commitment(args.commit_db, args.manifest)
            elif args.action == "verify-external-commitment":
                if not verify_commitment(args.commit_db, args.manifest, args.commitment):
                    raise ValueError("committed external receipt differs")
                result = {"status": "VERIFIED", "commitment_sha256": args.commitment}
            else:
                receipt = evaluate_commitment(args.commit_db, args.manifest, args.commitment)
                if args.out:
                    if args.out.exists():
                        if read_object(args.out, REPORT_LIMIT) != receipt:
                            raise ValueError("existing receipt differs")
                    else:
                        write_report(args.out, receipt)
                result = {k: v for k, v in receipt.items() if k != "validation"}
        elif args.action in {
            "factor-explore",
            "factor-review",
            "verify-factor-review",
            "factor-review-register",
            "factor-review-first",
            "verify-factor-review-commitment",
        }:
            from dataclasses import replace

            from .factor_exploration import explore, review
            from .market import load_market, load_profile
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            if args.profile and not args.csv:
                raise ValueError("market profile needs matching local training CSV")
            market_data = load_market(args.csv, load_profile(args.profile)) if args.profile else None
            snapshot = market_data.snapshot if market_data else load(args.csv) if args.csv else synthetic()
            source = "market_profile" if market_data else "user_csv" if args.csv else "synthetic"
            paths = [args.catalog, args.csv, args.profile]
            if args.action != "factor-explore":
                paths.extend(
                    [
                        args.manifest,
                        getattr(args, "out", None),
                        getattr(args, "report", None),
                        getattr(args, "commit_db", None),
                    ]
                )
            if getattr(args, "commit_db", None) and args.commit_db.resolve() in {
                p.resolve()
                for p in (args.catalog, args.csv, args.profile, args.manifest, getattr(args, "out", None))
                if p is not None
            }:
                raise ValueError("external commitment journal cannot overwrite inputs")

            if args.db.resolve() in {p.resolve() for p in paths if p is not None}:
                raise ValueError("journal must not overwrite training or external inputs")
            config = Config(**{name: getattr(args, name) for name in Config.__dataclass_fields__})
            if market_data:
                if args.fee_fixed != Config().fee_fixed or args.fee_bps != Config().fee_bps:
                    raise ValueError("market fees come from the declared profile")
                config = replace(config, fee_fixed=market_data.profile.fixed_fee, fee_bps="0")
            catalog = read_object(args.catalog)
            if args.action == "factor-explore":
                result = explore(
                    snapshot,
                    catalog,
                    args.db,
                    config,
                    source=source,
                    market=market_data,
                    budget=args.budget,
                    seal=args.seal,
                    audit=args.audit,
                )
            elif args.action in {"factor-review-register", "factor-review-first", "verify-factor-review-commitment"}:
                from .external_commitment import create_commitment, evaluate_commitment, verify_commitment

                trained = explore(
                    snapshot, catalog, args.db, config, source=source, market=market_data, budget=0, audit=True
                )
                if args.action == "factor-review-register":
                    result = create_commitment(args.commit_db, args.manifest, sealed_training=trained)
                elif args.action == "verify-factor-review-commitment":
                    if not verify_commitment(args.commit_db, args.manifest, args.commitment, sealed_training=trained):
                        raise ValueError("committed sealed external receipt differs")
                    result = {"status": "VERIFIED", "commitment_sha256": args.commitment}
                else:
                    receipt = evaluate_commitment(
                        args.commit_db, args.manifest, args.commitment, sealed_training=trained
                    )
                    if args.out:
                        if args.out.exists():
                            if read_object(args.out, REPORT_LIMIT) != receipt:
                                raise ValueError("existing receipt differs")
                        else:
                            write_report(args.out, receipt)
                    result = {k: v for k, v in receipt.items() if k != "validation"}
            else:
                report = review(snapshot, catalog, args.db, args.manifest, config, source=source, market=market_data)
                if args.action == "factor-review":
                    write_report(args.out, report)
                    result = {"status": "SIMULATED", "schema": report["schema"]}
                else:
                    if report != read_object(args.report, REPORT_LIMIT):
                        raise ValueError("sealed external review recomputation differs")
                    result = {"status": "VERIFIED", "schema": report["schema"]}
        elif args.action in {"external-validate", "verify-external", "external-demo"}:
            from .independent_validation import validation_report, verify_validation, write_demo
            from .strategy_research import REPORT_LIMIT, read_object, write_report

            if args.action == "external-demo":
                manifest = write_demo(args.out)
                result = {"status": "CREATED_ARTIFICIAL_DESCRIPTIVE_FIXTURE", "manifest": str(manifest)}
            elif args.action == "external-validate":
                report = validation_report(args.manifest)
                write_report(args.out, report)
                result = {
                    "status": "SIMULATED",
                    "schema": report["schema"],
                    "statistical_status": report["statistical_status"],
                }
            else:
                report = read_object(args.report, REPORT_LIMIT)
                if not verify_validation(args.manifest, report):
                    raise ValueError("external validation report recomputation differs")
                result = {"status": "VERIFIED", "schema": report["schema"]}
        elif args.action in {
            "strategy-backtest",
            "strategy-study",
            "strategy-family",
            "verify-strategy",
            "factor-learn",
        }:
            from dataclasses import replace

            from .market import load_market, load_profile
            from .strategy_dsl import ExpressionStrategy
            from .strategy_research import (
                REPORT_LIMIT,
                expression_report,
                expression_study,
                read_object,
                verify_expression,
                write_report,
            )

            if args.profile and not args.csv:
                raise ValueError("market profile needs matching local CSV")
            market_data = load_market(args.csv, load_profile(args.profile)) if args.profile else None
            snapshot = market_data.snapshot if market_data else load(args.csv) if args.csv else synthetic()
            source = "market_profile" if market_data else "user_csv" if args.csv else "synthetic"
            if args.action == "factor-learn":
                from .factor_learning import learn_family_training

                report = read_object(args.report, REPORT_LIMIT)
                if report.get("source") != source:
                    raise ValueError("report data source mismatch")
                if args.db.resolve() in {p.resolve() for p in (args.report, args.csv, args.profile) if p is not None}:
                    raise ValueError("journal must not overwrite research inputs")
                result = learn_family_training(snapshot, report, args.db, market=market_data, budget=args.budget)
            elif args.action == "verify-strategy":
                report = read_object(args.report, REPORT_LIMIT)
                if report.get("source") != source or not verify_expression(snapshot, report, market_data):
                    raise ValueError("strategy report recomputation differs")
                result = {"status": "VERIFIED", "schema": report["schema"], "input_sha256": snapshot.sha256}
            else:
                config = Config(**{name: getattr(args, name) for name in Config.__dataclass_fields__})
                if market_data:
                    if args.fee_fixed != Config().fee_fixed or args.fee_bps != Config().fee_bps:
                        raise ValueError("market fees come from the declared profile, not manual overrides")
                    config = replace(config, fee_fixed=market_data.profile.fixed_fee, fee_bps="0")
                if args.action == "strategy-backtest":
                    report = expression_report(
                        snapshot,
                        ExpressionStrategy.from_spec(read_object(args.spec)),
                        config,
                        source=source,
                        market=market_data,
                    )
                else:
                    report = expression_study(
                        snapshot,
                        read_object(args.catalog if args.action == "strategy-family" else args.grid),
                        config,
                        source=source,
                        market=market_data,
                        min_train=args.min_train,
                        test_size=args.test_size,
                        gap=args.gap,
                        robust=args.action == "strategy-family" or args.robust,
                        family=args.action == "strategy-family",
                    )
                write_report(args.out, report)
                result = {"status": "SIMULATED", "schema": report["schema"], "report": str(args.out)}
                if "research_status" in report:
                    result["research_status"] = report["research_status"]
        elif args.action in {"live-init", "live-poll", "live-status", "live-import", "live-import-batch"}:
            import math
            import time

            from .live_data import QuoteStore, read_local_quote, read_local_quote_batch

            if args.action == "live-init":
                QuoteStore.create(args.db)
                result = {"status": "CREATED_LOCAL_QUOTE_CACHE"}
            else:
                if args.action in {"live-import", "live-import-batch"} and args.input.resolve() == args.db.resolve():
                    raise ValueError("quote database must not also be the input")
                quote = read_local_quote(args.input) if args.action == "live-import" else None
                batch = read_local_quote_batch(args.input) if args.action == "live-import-batch" else None
                if args.action == "live-poll" and (
                    not 1 <= args.count <= 120 or not math.isfinite(args.interval) or not 2 <= args.interval <= 60
                ):
                    raise ValueError("polling requires 1..120 requests and 2..60 seconds between requests")
                if not args.db.exists() and getattr(args, "create", False):
                    store = QuoteStore.create(args.db)
                else:
                    store = QuoteStore(args.db)
                if args.action == "live-status":
                    result = store.status(args.provider, args.market, args.instrument)
                elif args.action == "live-import":
                    result = store.ingest_local(quote)
                    if result["last_result"] not in {"accepted", "duplicate"}:
                        exit_code = 3
                elif args.action == "live-import-batch":
                    statuses = store.ingest_local_batch(batch)
                    counts = {}
                    for item in statuses:
                        k = item["last_result"]
                        counts[k] = counts.get(k, 0) + 1
                    result = {
                        "schema": "evoquant.local-quote-batch-result/1",
                        "count": len(statuses),
                        "result_counts": counts,
                        "fresh_for_display": sum(s["fresh_for_display"] for s in statuses),
                        "network_calls": 0,
                        "execution_enabled": False,
                        "statuses": statuses,
                    }
                    if any(s["last_result"] not in {"accepted", "duplicate"} for s in statuses):
                        exit_code = 3
                else:
                    observations = []
                    for i in range(args.count):
                        if i:
                            time.sleep(args.interval)
                        result = store.poll_okx(args.instrument)
                        observations.append(result)
                        if result["skip_reason"] or not result["fresh_for_display"]:
                            exit_code = 3
                        if result["last_result"] == "http_403":
                            break
                    if args.count != 1:
                        result = {"status": "READ_ONLY_POLLING", "observations": observations}
        elif args.action in {"paper-init", "paper-apply", "paper-status"}:
            from .paper import PaperJournal, read_events

            if args.action == "paper-init":
                journal = PaperJournal.create(args.db, currency=args.currency, cash=args.cash, kind=args.kind)
                result = journal.status()
            else:
                journal = PaperJournal(args.db)
                if args.action == "paper-apply":
                    if args.events.resolve() == args.db.resolve():
                        raise ValueError("paper database must not also be event input")
                    receipts = journal.apply_many(read_events(args.events))
                    result = {"status": "SIMULATED", "receipts": receipts, "account": journal.status()}
                else:
                    result = journal.status()
        elif args.action == "paper-history":
            from .history_paper import run_history
            from .market import load_profile

            profile = load_profile(args.folder / "profile.json")
            config = Config(
                initial_cash=args.initial_cash,
                fee_fixed=profile.fixed_fee,
                fee_bps="0",
                slippage_bps=args.slippage_bps,
                max_allocation=args.max_allocation,
                max_drawdown=args.max_drawdown,
                max_volume_fraction=args.max_volume_fraction,
            )
            result = run_history(
                args.folder,
                args.db,
                calendar=args.calendar,
                config=config,
                strategy=Strategy(args.strategy, args.lookback),
                max_sessions=args.max_sessions,
                create=args.create,
                create_only=args.create_only,
            )
        elif args.action == "history-sample":
            from .plotly_sample import fetch_sample

            folder = fetch_sample(args.cache, args.offline)
            result = {"folder": str(folder), "status": "CACHED", "availability": "assumed close+1h"}
        elif args.action == "history-import":
            from .history import CSVSource, import_history
            from .market import load_profile

            folder = import_history(
                CSVSource(args.source, args.csv), load_profile(args.profile), args.as_of, args.cache
            )
            result = {"folder": str(folder), "status": "CACHED"}
        elif args.action == "verify-history":
            from .history import verify_calendar, verify_history

            result = {"status": "VERIFIED", "manifest": verify_history(args.folder)}
            if args.calendar:
                result.update(verify_calendar(args.folder, args.calendar))
        elif args.action == "replay":
            result = replay(args.manifest)
        elif args.action in {"transfer-demo", "transfer-study", "verify-transfer", "transfer-learn"}:
            from dataclasses import asdict

            from .report import encoded
            from .transfer import (
                learn_transfer_training,
                load_study,
                transfer_fixtures,
                transfer_study,
                verify_transfer,
            )

            if args.action == "transfer-demo":
                args.out.mkdir(parents=True, exist_ok=False)
                spec = {
                    "schema": "evoquant.transfer-input/1",
                    "cutoff": "2020-06-15T00:00:00Z",
                    "gap": 1,
                    "test_sessions": 60,
                    "initial_cash": "1000000",
                    "markets": {},
                }
                for name, (profile, raw) in transfer_fixtures().items():
                    root = args.out / name
                    root.mkdir()
                    (root / "profile.json").write_bytes(encoded(asdict(profile)))
                    (root / "market.csv").write_bytes(raw)
                    spec["markets"][name] = {"profile": f"{name}/profile.json", "csv": f"{name}/market.csv"}
                manifest = args.out / "study.json"
                manifest.write_bytes(encoded(spec))
                datasets, options = load_study(manifest)
                report = transfer_study(datasets, **options)
                path = args.out / "report.json"
                path.write_bytes(encoded(report))
                result = {"status": "SYNTHETIC_SIMULATION", "markets": len(report["folds"]), "report": str(path)}
            else:
                datasets, options = load_study(args.manifest)
                if args.action == "transfer-study":
                    report = transfer_study(datasets, **options)
                    args.out.parent.mkdir(parents=True, exist_ok=True)
                    with args.out.open("xb") as f:
                        f.write(encoded(report))
                    result = {"status": "SIMULATED", "markets": len(report["folds"]), "report": str(args.out)}
                else:
                    if (
                        args.report.is_symlink()
                        or not args.report.is_file()
                        or args.report.stat().st_size > 64 * 1024 * 1024
                    ):
                        raise ValueError("transfer report must be a regular file <=64 MiB")
                    report = json.loads(args.report.read_bytes())
                    if not isinstance(report, dict) or (
                        report.get("cutoff") != options["cutoff"]
                        or report.get("gap") != options["gap"]
                        or report.get("test_sessions") != options["test_sessions"]
                        or report.get("initial_cash_each_quote_currency") != options["initial_cash"]
                    ):
                        raise ValueError("transfer report differs from declared inputs or recomputation")
                    if args.action == "transfer-learn":
                        if args.db.resolve() in {args.report.resolve(), args.manifest.resolve()}:
                            raise ValueError("CGK database must not overwrite report or manifest")
                        result = learn_transfer_training(datasets, report, args.db)
                    else:
                        if not verify_transfer(datasets, report):
                            raise ValueError("transfer report recomputation differs")
                        result = {"status": "VERIFIED", "markets": len(report["folds"])}
        elif args.action in {"market-demo", "market-backtest", "verify-market"}:
            from dataclasses import asdict, replace

            from .market import (
                load_market,
                load_profile,
                market_report,
                mechanism_fixtures,
                parse_market,
                verify_market,
            )
            from .report import encoded

            if args.action == "market-demo":
                args.out.mkdir(parents=True, exist_ok=False)
                summaries = {}
                for name, (profile, raw) in mechanism_fixtures(args.sessions).items():
                    data = parse_market(raw, profile)
                    config = replace(Config(), initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
                    report = market_report(data, config)
                    directory = args.out / name
                    directory.mkdir()
                    for path, body in (
                        ("profile.json", encoded(asdict(profile))),
                        ("market.csv", raw),
                        ("report.json", encoded(report)),
                    ):
                        with (directory / path).open("xb") as f:
                            f.write(body)
                    summaries[name] = {
                        "fills": report["result"]["metrics"]["fills"],
                        "identity_sha256": report["identity_sha256"],
                    }
                result = {"status": "SYNTHETIC_SIMULATION", "markets": summaries}
            else:
                profile = load_profile(args.profile)
                data = load_market(args.csv, profile)
                if args.action == "market-backtest":
                    config = Config(
                        initial_cash=args.initial_cash,
                        fee_fixed=profile.fixed_fee,
                        fee_bps="0",
                        slippage_bps=args.slippage_bps,
                        max_allocation=args.max_allocation,
                        max_drawdown=args.max_drawdown,
                        max_volume_fraction=args.max_volume_fraction,
                    )
                    report = market_report(data, config, Strategy(args.strategy, args.lookback))
                    args.out.parent.mkdir(parents=True, exist_ok=True)
                    with args.out.open("xb") as f:
                        f.write(encoded(report))
                    result = {"status": "SIMULATED", "market": profile.market, "report": str(args.out)}
                else:
                    if (
                        args.report.is_symlink()
                        or not args.report.is_file()
                        or args.report.stat().st_size > 64 * 1024 * 1024
                    ):
                        raise ValueError("market report must be a regular file <=64 MiB")
                    report = json.loads(args.report.read_bytes())
                    if not isinstance(report, dict) or not verify_market(data, report):
                        raise ValueError("market report recomputation differs")
                    result = {"status": "VERIFIED", "market": profile.market, "identity_sha256": data.snapshot.sha256}
        elif args.action in {"market-walkforward", "verify-market-walkforward"}:
            from dataclasses import replace

            from .market import load_market, load_profile
            from .report import encoded
            from .walkforward import market_walkforward, verify_market_walkforward

            profile = load_profile(args.profile)
            data = load_market(args.csv, profile)
            if args.action == "market-walkforward":
                config = replace(Config(), initial_cash=args.initial_cash, fee_fixed=profile.fixed_fee, fee_bps="0")
                report = market_walkforward(
                    data, config=config, min_train=args.min_train, test_size=args.test_size, gap=args.gap
                )
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("xb") as f:
                    f.write(encoded(report))
                result = {"status": "SIMULATED", "market": profile.market, "folds": len(report["folds"])}
            else:
                if (
                    args.report.is_symlink()
                    or not args.report.is_file()
                    or args.report.stat().st_size > 64 * 1024 * 1024
                ):
                    raise ValueError("market rolling report must be a regular file <=64 MiB")
                report = json.loads(args.report.read_bytes())
                if not isinstance(report, dict) or not verify_market_walkforward(data, report):
                    raise ValueError("market rolling report recomputation differs")
                result = {"status": "VERIFIED", "market": profile.market, "folds": len(report["folds"])}
        elif args.action in {"walkforward", "verify-walkforward"}:
            from .report import encoded
            from .walkforward import verify_walkforward, walkforward

            snapshot = load(args.csv) if args.csv else synthetic()
            if args.action == "walkforward":
                report = walkforward(
                    snapshot,
                    min_train=args.min_train,
                    test_size=args.test_size,
                    gap=args.gap,
                    source="user_csv" if args.csv else "synthetic",
                )
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("xb") as f:
                    f.write(encoded(report))
                result = {"status": "SIMULATED", "folds": len(report["folds"]), "report": str(args.out)}
            else:
                if (
                    args.report.is_symlink()
                    or not args.report.is_file()
                    or args.report.stat().st_size > 32 * 1024 * 1024
                ):
                    raise ValueError("rolling report must be a regular file of at most 32 MiB")
                report = json.loads(args.report.read_bytes())
                if not isinstance(report, dict) or not verify_walkforward(snapshot, report):
                    raise ValueError("rolling report recomputation differs")
                result = {"status": "VERIFIED", "folds": len(report["folds"])}
        elif args.action == "research":
            from .research import research

            if args.csv and args.csv.resolve() == args.db.resolve():
                raise ValueError("research database must not overwrite input CSV")
            result = research(load(args.csv) if args.csv else synthetic(), args.db, budget=args.budget)
        elif args.action == "validate":
            from .validation import mechanism_data, validate

            paths = [args.study_csv, args.review_csv, args.monitor_csv]
            if args.demo_fixture:
                if any(paths):
                    raise ValueError("demo fixture cannot be mixed with CSV inputs")
                train, review, monitor = synthetic(), *mechanism_data()
                source = "synthetic_mechanism"
            else:
                if not all(paths):
                    raise ValueError("provide study, review and monitoring CSVs or --demo-fixture")
                if any(path.resolve() == args.db.resolve() for path in paths):
                    raise ValueError("database must not overwrite CSV")
                train, review, monitor = (load(path) for path in paths)
                source = "user_csv"
            result = validate(
                train,
                review,
                monitor,
                args.db,
                window_size=args.window_size,
                budget_windows=args.budget_windows,
                source=source,
                audit_existing=args.audit_existing,
            )
        else:
            config = Config(**{name: getattr(args, name) for name in Config.__dataclass_fields__})
            snapshot = synthetic() if args.action == "demo" else load(args.csv)
            manifest = write_run(
                args.out, snapshot, config, args.lookback, "synthetic" if args.action == "demo" else "user_csv"
            )
            result = {
                "status": "SIMULATED",
                "report": str(args.out / "report.html"),
                "input_sha256": manifest["data_sha256"],
            }
    except (ValueError, OSError, TypeError, KeyError, sqlite3.Error) as exc:
        print(f"evoquant: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return exit_code
