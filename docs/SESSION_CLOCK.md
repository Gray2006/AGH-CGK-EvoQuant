# Read-only session and evidence clock

Session schedules differ by venue, date and time zone. A closed market is not a failed quote feed, and recent data just before an opening bell or during a lunch break is not evidence from the current interval. The standalone clock accepts a **complete, explicitly declared local calendar** and does not infer a holiday, partial day, trading rule, or market-data entitlement. It never requests quotes or places orders.

## Local input schema

On hosts without an operating-system timezone database (notably Windows), install the optional `calendar` extra (`pip install "agh-cgk-evoquant[calendar]"`); the ordinary model-free core remains dependency-free. Missing timezone data fails closed instead of guessing daylight-saving rules.

`evoquant.session-clock/1` requires exactly `schema`, `market`, `source`, `known_at`, `first_day`, `last_day`, and `sessions`. All covered local dates must be listed, including closed days (`intervals: []`). Each open day lists sorted, disjoint pairs of canonical UTC timestamps; settlement and price limits are outside this module. `known_at` denotes when the supplied calendar evidence was available. Supported market labels are `CN_A`, `HK_EQUITY`, `US_EQUITY`, `CRYPTO_SPOT`, using their respective local date boundaries, including US daylight-saving time. The user must verify exchange/vintage/source; a fixture does not establish a complete or accurate official schedule.

```json
{"schema":"evoquant.session-clock/1","market":"CN_A","source":"synthetic-example","known_at":"2026-12-01T00:00:00Z","first_day":"2026-12-31","last_day":"2027-01-01","sessions":[{"date":"2026-12-31","intervals":[["2026-12-31T01:30:00Z","2026-12-31T03:30:00Z"],["2026-12-31T05:00:00Z","2026-12-31T07:00:00Z"]]},{"date":"2027-01-01","intervals":[]}]}
```

```sh
python -m evoquant.session_clock ./calendar.json --as-of 2027-01-01T03:00:00Z --source-time 2026-12-31T07:00:00Z
```

The report distinguishes `calendar_state` (`unknown`, `closed_date`, `before_open`, `open`, `session_break`, `after_close`) from `source_status` (`unavailable`, `clock_skew`, `recent`, `stale`). `eligible_current_interval` is true only for a recent nonfuture source timestamp inside the same open interval. It is an evidence gate, not a financial signal, and does not establish that the quoted price is correct. Missing coverage or vintage cannot become a positive signal.

Use the importable `SessionClock.outcome_day(issued_on, offset, as_of=...)` or CLI `--issued-on DATE --offset 1` for the nth later trading date, and only after its declared close. It counts trade sessions, not elapsed dates, and returns `null` when the required outcome session is not covered or has not closed. The clock may be integrated with a later tracking ledger without altering historical report contracts. It does not evaluate price/returns, make investment decisions, or authenticate providers.

Tests use bounded synthetic calendar patterns, including three explicitly closed dates, lunch transitions, a US daylight-saving example and a declared crypto UTC day. No market data or provider authorization is assumed, and existing desktop, online and legacy format behavior is unchanged.

## Optional online quote page

Supply a local, reviewed `CN_A` calendar when starting the private research gateway:

```sh
python -m evoquant online-serve --workspace ./evo-online-workspace --session-calendar ./calendar.json
```

This does not enable any data provider (the existing explicit quote-provider option remains separate). The same authenticated quote API exposes `session_clock` only when configured and leaves the existing `freshness` and observation fields unchanged. The phone/desktop web quote page clearly labels open, closed, lunch, unknown coverage and whether a quote time is usable as current-interval evidence. The server loads the file once at startup; after updating evidence, review the new file and restart the service. No calendar upload, arbitrary remote path lookup, execution/trading route or additional background provider calls are introduced.

The gateway CI additionally exercises the actual loopback CLI, explicit calendar, and closed-date labels in phone and desktop browser viewports using a synthetic schedule and a disabled provider. No external quote request is made. Local environments without the browser executable must report that browser check as unavailable, not passed.

## Optional daily simulation ledger acceptance (research candidate)

`python -m evoquant.fund_daily --workspace ./isolated-simulation --preference 均衡 --session-calendar ./reviewed-calendar.json`

The explicit calendar mode keeps both fixed-six and mainland simulation refreshes
out of closed dates and unknown coverage, with no feed attempts or settlement
observations on those dates. It retains the existing mainland 15:15 processing
cutoff in addition to the declared end of the session. `--require-session-calendar`
without a file explicitly enters unknown-calendar mode. Invalid files fail closed.
Omitting both options preserves the prior weekday behavior, not recommended for
calendar-aware research. No automatic desktop default or real order path is changed.

The existing `operations.missing_weekdays` and `forward` fields remain legacy
metrics. Forward forecasts were trained on consecutive recorded NAV observations,
not on an enforced exchange-session horizon. `calendar_operations` adds a covered
scheduled-session denominator and separately counts observed, missing, unsettled
and historical closed-date observations; unknown coverage returns null metrics.
`calendar_forward` audits only the legacy forecast subset for which the next
recorded NAV is exactly the next scheduled session, the schedule was available
at issuance, both positions are verified and a portfolio had exposure. The
paired comparison uses this same eligibility rule. Missing target sessions or
unknown schedules are not counted as wins/losses. This is an audit of captured
historical forecasts, not a new trained forecast or evidence of returns.
