# Trade / wait / target-duration research

This standalone extension evaluates when a long-only strategy should target exposure or remain in cash, and how long a target may remain active. It deliberately reuses the existing daily execution engine, including next-open orders, fees, slippage, participation, cash, risk and declared market-side restrictions. It neither places trades nor promises a profitable policy. The original conversation's unpushed code is unavailable, so this is not a claim that the original dynamic allocation or intraday modules have been merged.

## Fixed experiment protocol

- Training-only candidate catalogue: mean windows 5 and 20 completed daily closes, target-long streak caps 3, 10 and 20. A broken trend or expired streak requests cash for at least one signal. Target duration does not guarantee fills or an actual holding limit.
- Same-cost cash, buy-and-hold and fixed 20-day trend baselines in both normal and double-cost runs. Training must beat cash and trend, avoid a stop, trade at least once and stay within the hold baseline's drawdown. Choose the qualifying candidate with maximum stressed net return, then smallest stressed drawdown and turnover; otherwise cash. Evaluation must additionally beat hold at both costs. Do not select a replacement based on the evaluation result.
- Expanding training, explicit purge, nonoverlapping holdout windows, reset account for each. The report retains every trial and failure. Exact replay validates every field; CGK v1.2.0 imports only Boolean training outcomes and their frozen identities into its bounded `TaskLedger`. Re-running resumes idempotently; audit detects inconsistent receipts; holdout results are not imported into CGK. The host, not CGK or an LLM, owns the backtest and selection gate. No model Tokens or deployment.
- Real-data verification protocol (freeze before reading subset outcomes): choose symbols `000001`, `600000`, `601318` by explicit declaration, 180 trading dates ending 2026-04-02 (before previous scanner evaluation window), expanding 80 train / 45 test / 1 purge. Reject missing dates, ST, different prior-close reference, ex-right events, missing or inconsistent raw bars. No substitutions. Source: previously hash-verified FREE_DATA_v0 historical DB. Theoretical ordinary 10% bands, illustrative 100-share lot, fixed 5 yuan and 3/8 bps buy/sell, 10 bps slippage, next-opening limits blocked from opening price. Assumed session timestamps; actual exchange quotes, spread, corporate action and complete market membership are not independently certified. Results are retrospective sample research, not a population-wide profitability test. No raw database redistributed.

## CLI

```sh
python -m evoquant decision-study --out local-demo.json
python -m evoquant verify-decision-study --report local-demo.json
python -m evoquant decision-learn --report local-demo.json --db learning.sqlite --budget 6
python -m evoquant decision-learn --report local-demo.json --db learning.sqlite
python -m evoquant decision-learn --report local-demo.json --db learning.sqlite --budget 0
```

For declared real-data inputs add `--csv <file> --profile <market-profile.json>` to each invocation. Reports use safe exclusive output paths; journal budget is 0–72, zero audits existing evidence without adding new receipts. Fixed cost profile and split recorded in report. No API credentials, network or live order channel. A positive research gate does not approve any strategy for live use.

Input quality result (before evaluating performance): all three predeclared 180-session inputs had one invalid corporate-action/reference row (000001: 2025-10-15; 600000: 2025-07-16; 601318: 2025-10-24), so the first protocol rejects all three. A separately declared feasibility protocol preserves the same three names, takes their common contiguous suffix strictly after the latest invalid row, requires at least 96 clean sessions, and uses 45 training / 25 evaluation / 1 purge. It is an engineering feasibility test, not the original frozen 180-session evaluation; no selection based on returns, no substitutions.

### Observed feasibility result

The second protocol accepted 106 consecutive common trading dates (318 real historical bars across the three fixed names); two nonoverlapping 25-session evaluation windows per symbol. Exact report replay succeeded for all three. Five folds selected cash at training; the sixth selected a 20-close / 10-target-close policy but recorded zero evaluation fills. All six failed the promotion gate. Each fold contributes six CGK training receipts, 36 total; each symbol was run in three separate CLI processes with budget 4, a completion pass, and a zero-budget audit (0 new receipts). No evaluation result was imported, no model Tokens and no live orders. The short evaluation starts cold, which limits long-lookback opportunity; these results are neither a proof of alpha nor a claim about future returns. Preserve this negative evidence and use a separately frozen longer clean dataset or a new causal warm-start protocol for future comparison; do not retune and reuse these six windows as independent confirmation.
