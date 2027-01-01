# Phase 8 cumulative research integration
The local integration branch begins at official v0.15.0 commit
`723f5cd962256581b7196e2917ff74e2b2589b04`. It preserves the public release
number, online/live execution restrictions, all existing report schemas and
the direct Git CGK pin. Nothing in this branch automatically deploys a
strategy; mobile development remains frozen.

## Optional parser and native rank routes
Rust is used only for a deterministic, bounded ranking kernel. Python
continues to own validation, accounting, time/evidence and learning. Install
the native package from the locked `native-binding/` and `native/` sources
(Maturin, PyO3 ABI3). For a reviewed local wheelhouse supplying the exact
native and CGK candidates, the explicit extras are `native-rank` and
`integrated-cgk`; they do not change the normal `cgk` extra's official
Git dependency.

The existing market scan CLI retains the Python default:
`evoquant market-scan --manifest ... --roster ... --bars ... --out ...`.
Optional research flags are `--experimental-input-cache`,
`--experimental-input-adaptive`, `--experimental-auto` (adaptive parser
with Python ranking), and `--experimental-rank-native` (requires compatible
extension). No general whole-path speed improvement was proven. Explicit
adaptive/native can be combined; auto and native are mutually incompatible.
Tests compare the exact original local Git baseline without fetching code.

## Evidence and schedules
Strict shadow registration/review/cycle (`--strict-evidence`) rejects possible
economic path replay and preserves the legacy explicitly selected route;
no independent source proof or trading eligibility is inferred. The separate
`--business-calendar` + pinned SHA on strict shadow registration is a
reference-only lane, not a forecasting or trading lane. Optional daily
simulation `--session-calendar` uses the already existing SessionClock to
distinguish closed/unknown days from feed failures and to audit exact scheduled
horizon comparisons; see SESSION_CLOCK.md. Neither the calendar nor a local
checksum authenticates a provider, vintage or historical market outcome.

## Acceptance and rollback
Original release and user histories are preserved. Use a new workspace and
separate strict research ledgers, never a live account. Install reviewed wheel
in a fresh environment, choose the original release for rollback and reopen
only a backup/read-only copy of existing data. Formal v1.0 gates still require
dual-source whole-market entitlement and continuity, independent calibrated
net-of-cost strategy benefit, real long-run simulation/operations, trusted
Windows packaging and actual runtime compatibility. These tests do not satisfy
those gates.

### Frozen offline scan preview
The separately built, explicitly native-capable Windows validation package
bundles the optional ranking extension. The standard package deliberately
excludes it. Both continue to open the identical ordinary desktop UI by
default. For local, disclosed research CSVs, the executable supports:

```text
EvoQuant.exe --offline-market-scan --manifest manifest.json --roster roster.csv --bars bars.csv --out report.json --receipt receipt.json --backend auto
```

Supported modes are legacy, cache, auto, native and adaptive-native. Choose
native only in the separately validated native-capable package. If the
extension is absent or incompatible, the command exits 2 with a typed
receipt and creates no report. Reports and receipts must be distinct new
files. This mode never initializes a brokerage route or GUI, and auto
continues to use Python ranking. No package is a formal release or a proof
of market-data quality, trading performance, or trusted installer signature.
