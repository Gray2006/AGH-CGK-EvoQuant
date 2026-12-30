# Local minute feed continuity audit

The existing intraday snapshot evaluates a **single display cross-section**; the daily market archive stores immutable *daily* captures; the SessionClock identifies trading intervals but does not check the sequence of observations across them. A fresh cross-section is not proof of continuous coverage before the observation. The synthetic regression in `tests/test_minute_feed_audit.py` demonstrates this: the existing snapshot has 1,000 fresh eligible symbols, yet a 30-minute declared window with only the final minute present has 30,000 required symbol-minute slots, only 1,000 timely slots and 29,000 due-but-missing slots. This is a deliberate separate audit, not a change to the original snapshot, scanner, historical archive or strategy contracts.

## What the audit does

- Accepts only explicit local input bytes. No network, provider login, token, brokerage, automated execution, or market-data service is connected. The scope is a declared sample/normalized authorized local export, **not verified whole-market coverage**.
- Generates expected **closed minute bars**, once per declared security per trading minute from `SessionClock`. Full calendar coverage of `[window_start, as_of)` is mandatory; calendar and roster must be known by window start. No guess about holidays, elapsed calendar days, opening hours, or holidays outside that calendar; a missing/closed period is not converted into “100%”.
- Reads append-ordered batch records and causal receipt times. It reports gaps from declared sequence number 1 through the last received sequence number (never invents a trailing sequence count), explicit failed/empty-success batches, undeclared symbol, premature/unclosed rows, closed/break/out-of-window rows, invalid OHLCV, and exact numeric duplicate or conflicting rows.
- Classifies each expected slot into timely, late-first-receipt, disputed, due missing, or pending missing. Arrival exactly at the declared deadline is timely; missing at that deadline is due. Exact retries are counted but do not inflate coverage; any conflicting payload quarantines the slot even when a third delivery matches the first. A late retry does not change a first timely receipt. Explicit zero-volume bars can be counted as observations but are never treated as fill or liquidity evidence. Failed batches and anomalies conservatively prevent a complete-window status.
- Per-symbol counts and up to 100 deterministic affected-slot examples per category identify what needs inspection; the examples are truncated, not the counts. Status is `complete_declared_window`, `awaiting_receipts`, `incomplete_or_disputed` or `no_closed_minutes`. The last has a null denominator. A complete window means only that the declared bounded input met these delivery checks; by design it never establishes authentication, completeness of the real market, strategy validity, finalized daily bars, live feed or price executability.

## Input

Provide three bounded local regular files. All timestamps are canonical UTC `YYYY-MM-DDTHH:MM:SSZ` and all calendar interval endpoints overlapping the audit window are minute-aligned. The window is at most 31 days; the symbol list contains 1–1,000 sorted distinct literal identifiers (market-specific qualification is the caller's responsibility); at most 100,000 expected slots, 10,000 batches, 150,000 rows, 16 MiB of JSONL bytes, 512 KiB calendar. Split larger authorized exports by independent bounded window and declared universe. This deliberately does not pretend that a single audit covers all listed financial instruments.

`calendar.json` uses `evoquant.session-clock/1` exactly (see `SESSION_CLOCK.md`). State the entire duration, including closed local dates, and a genuine vintage. Equities, crypto session schedules are explicit rather than assumed. There is no official exchange calendar downloaded by this tool.

`batches.jsonl` has one JSON object per line, LF-terminated, no blank lines. Normalized completed bars must use **minute start** (not source quote time, candle end label, daily OHLC, order book, or tick); `recorded_at` is declared batch receipt time, not an observed exchange execution timestamp. For example, a fictional minute ending 01:31Z:

```json
{"seq":1,"status":"ok","requested_at":"2027-01-04T01:31:00Z","recorded_at":"2027-01-04T01:31:05Z","rows":[{"symbol":"SH.600000","minute_start":"2027-01-04T01:30:00Z","open":"10","high":"10.20","low":"9.90","close":"10.10","volume":"100"}]}
```

Fields are exact, no unknown or duplicate JSON keys, decimal strings finite/bounded (no exponent, negative prices, or negative volume), positive OHLC with coherent bounds. `status` is `ok` or `failed`; failed rows must be empty. `seq` must strictly increase in recorded order. `requested_at <= recorded_at <= as_of`; requests belong to this audit window. A duplicate batch sequence is a structural input error, distinct from a repeated observation in a subsequent batch. For an empty capture file use zero bytes rather than a blank line. The final LF is the completed-record boundary; an incomplete line is refused rather than silently discarded.

`manifest.json` has precisely these fields; substitute the actual SHA-256 of both byte files (placeholders shown):

```json
{
  "schema":"evoquant.minute-feed-audit-input/1",
  "market":"CN_A",
  "source":"local:approved-file-fixture",
  "dataset_kind":"synthetic",
  "roster_source":"declared point-in-time synthetic roster",
  "roster_known_at":"2027-01-03T00:00:00Z",
  "symbols":["SH.600000"],
  "window_start":"2027-01-04T01:30:00Z",
  "as_of":"2027-01-04T01:31:40Z",
  "max_delivery_lag_seconds":30,
  "calendar_sha256":"<64 lowercase hex characters>",
  "batches_sha256":"<64 lowercase hex characters>"
}
```

`dataset_kind` must be `synthetic`, `sample`, or `declared_local_export`. Content hashes bind the supplied bytes but do **not** authenticate the provider or verify user-reported receipt timestamps, timestamp mapping, roster, data license, or calendar accuracy. Hashes can be produced using Python `hashlib.sha256(Path(file).read_bytes()).hexdigest()` or another trusted local tool. This is a common normalized format, not a vendor adapter.

## Run, verify and resume

```sh
python -m evoquant.minute_feed_audit --manifest manifest.json --calendar calendar.json --batches batches.jsonl --out audit.json
python -m evoquant.minute_feed_audit --manifest manifest.json --calendar calendar.json --batches batches.jsonl --verify audit.json
```

Writes to a new report only; verify recomputes exact canonical bytes. Preserve raw batches, calendar, manifest and report as independent evidence. A failed/interrupted fresh write is not a verified receipt.

To append a later audit of the **same declared window**, preserve the earlier `audit.json` and all original bytes, append complete new JSONL records without changing the existing prefix, increase `as_of`, and update only `batches_sha256` in addition to the cutoff. The later manifest binds the full appended capture. Run:

```sh
python -m evoquant.minute_feed_audit --manifest later-manifest.json --calendar calendar.json --batches later-batches.jsonl --prior audit.json --out later-audit.json
python -m evoquant.minute_feed_audit --manifest later-manifest.json --calendar calendar.json --batches later-batches.jsonl --prior audit.json --verify later-audit.json
```

The earlier audit must recompute from the exact prefix using its original cutoff and identical fixed configuration; every new record must have a receipt strictly after the previous cutoff. Rewritten/truncated prefixes, backdated new receipts, changed roster/calendar/deadline/window, or tampered prior counters fail closed. Legitimate late first receipts are allowed as evidence, explicitly late, never retrospectively counted timely. Preserve independently the earlier report; a digest is not a signature, and the checkpoint verifies the supplied predecessor only (not the whole history of omitted predecessor reports). It neither proves real-world capture provenance nor automatically fills gaps. To start a new window, make a distinct audit with new configuration, rather than silently resetting the existing one.

The existing Data workbench now includes **分钟数据连续性审计** for desktop and authenticated private online use. It accepts only the explicitly selected/uploaded, bounded manifest, calendar, JSONL batches, optional previous receipt and optional same-cutoff verification report. The output is a new immutable local artifact with a concise coverage, missing, late and disputed summary; the full artifact can be downloaded and recomputed. The stage never presents a live-connected badge from file input alone.
