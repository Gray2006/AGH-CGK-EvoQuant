# Frozen portfolio extreme-mark scenarios

Historical return, cost stress and observed drawdown from a backtest cannot tell the operator how concentrated existing positions behave under an independent sudden adverse mark. This additive report independently reruns the manifest's fixed generic integer-lot, same-currency portfolio and equal-hold comparison at normal and double costs. It uses each reconciled historical close holding vector, freezes quantities and cash, and applies the operator's separately declared per-asset price haircut to the marked value (rounding down in minor units). Each day is an independent hypothetical mark; shocks are never compounded, never change the historical signals or orders, and never assume liquidation or intrabar execution. If one holding falls and another is unchanged, remaining weight concentration may rise even without a new purchase.

Input contract `evoquant.portfolio-shock-input/1`: `portfolio_manifest_sha256` must match the canonical encoded portfolio manifest. `scenarios` declares 1–8 distinct IDs, exact haircut decimal strings between 0 and 1 for **every** asset, and positive `loss_limit` and `drawdown_limit`. The report records the ordinary replay metrics and curve digest, worst-loss and drawdown witnesses with positions/cash/marks, observed exposure, counts of loss/drawdown and portfolio cap threshold hits and undefined equity. A cash-only baseline is explicitly `no_exposure`, not proof of a resilient strategy. The drawdown denominator is the unshocked high-water mark including starting cash. No probability, expected loss, future return, market liquidity, FX, settlement, trading or automatic promotion is inferred. A no-breach result is only relative to the specified shocks and sampled historical positions, not safety certification.

Use the existing portfolio-workbench action **组合极端行情冲击** in desktop or authenticated online research. Select an existing owned portfolio run. It audits the fixed manifest configuration, not the per-fold selected allocations in a portfolio-study report. Leave the optional plan blank for two fixed illustrative common shocks (10%, 25% price haircuts; 10% portfolio immediate loss threshold and the manifest's own drawdown limit). Supply a bound JSON plan to test specific assets, and an existing report for exact replay. Old portfolio reports and source files remain unchanged. The full new immutable artifact can be downloaded from the private gateway; it never submits a trade.

Technical CLI:

```sh
python -m evoquant.portfolio_shock --manifest ./manifest.json --plan ./plan.json --out ./shock.json
python -m evoquant.portfolio_shock --manifest ./manifest.json --plan ./plan.json --verify ./shock.json
```

Synthetic mechanisms include a 100% mark loss on one of two equal holdings, increasing the other holding's weight beyond its original cap; a zero haircut control; common shocks; and an all-cash scenario. These are hypothetical fixtures and do not establish that the amounts or outcomes occur in a live market.

In the deterministic 240-session three-asset demo, the ordinary-cost strategy's worst hypothetical common-10% mark shock was about 8.97% of equity, and common-25% about 22.41%. The latter crossed its 10% immediate-loss threshold on 171 dates; under doubled costs, 169 dates crossed the same threshold. These illustrative adverse-mark results concern only the frozen synthetic portfolio, not actual market exposure or forecasts.
