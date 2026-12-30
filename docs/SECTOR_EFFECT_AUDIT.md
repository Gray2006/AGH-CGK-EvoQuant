# Sector-factor paired research

This research report asks whether sector-related information changes historical rank behavior beyond stock-only plus market breadth. It does **not** prove sector leadership causes a return. Both arms use the existing point-in-time roster, same coverage gate and same features, train on identical pre-holdout sampled rows, freeze coefficients, and rank the entire same eligible cross-section before any next-session labels are joined. In the ablated arm five sector-linked cross-sectional ranks are fixed at 0.5, the model's neutral center; market-wide breadth remains. The split and eligibility thresholds are fixed, not selected from the holdout. Sample-only panels remain insufficient; synthetic fixtures verify mechanics only.

The report provides exact ranking hashes and top-five result bounds for all four existing event definitions, record counts, overlap, and paired hit-rate difference intervals. Missing next-session outcomes remain unresolved without replacement. The interval is a worst/best missing-label bound, **not** a confidence interval. Market regimes are fixed before outcome lookup from same-day observed up-breadth: weak ≤40%, strong ≥60%, mixed otherwise, unknown if absent. At least eight decision dates, 95% pool and top-five label coverage and five populated slots per date are required even to publish a descriptive advantage status. No p-values, probability forecasts, causal conclusions, returns, fitted trading actions or automatic promotion are produced. Compare new independent evidence before changing any factor weights.

```sh
python -m evoquant.sector_effect_audit --manifest ./m.json --roster ./r.csv --bars ./b.csv --out ./sector-audit.json
python -m evoquant.sector_effect_audit --manifest ./m.json --roster ./r.csv --bars ./b.csv --verify ./sector-audit.json
```

In desktop and private online research workspaces select the existing full-market research audit and the new **板块因子对照审计** stage. It uses the same bounded input roles, immutable output, exact replay and authenticated report download. No new windows, network source, real-time signal or broker route is introduced. Reports retain both arms and all regimes; a sample dashboard explicitly says 证据不足 and 自动晋级 否.

In the deterministic 70-session/60-symbol synthetic fixture used by the regression suite, all four targets had 14 holdout dates, all classified strong; the two arms had identical planned-top-five hit rates (paired bounds 0 to 0). Weak and mixed regimes had no evidence. This negative result is retained; there is no claimed predictive or sector improvement.
