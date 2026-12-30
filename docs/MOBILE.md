# EvoQuant Mobile · independent preview

An additive, dependency-free read-only mobile research viewer using the exact
`evoquant.market-scan-report/1` output. This is a read-only browser viewer with an optional source-built Android preview, not a production mobile APK. The normal desktop and CLI remain available.

## Run locally

```sh
evoquant mobile-export --out mobile-preview
python -m http.server 8765 --bind 127.0.0.1 --directory mobile-preview
```

Open http://127.0.0.1:8765 on the same host. Import a market-scan JSON report
(max 32 MiB). For actual Android installation, serve these static files on an
authorized HTTPS origin and use the browser's install/add-to-home-screen
command. The localhost server above is deliberately not exposed to the LAN.
The service worker caches only the application shell, not research reports or
holdings. After reopening offline, import the report again.

- Market: declared scope and coverage, top five of each of four targets, search
  the complete ranking by code, observe sector and momentum details.
- Sector: existing peer-wide mean return and up breadth, not causal inference.
- Position: input shares, reference cost/price, hypothetical remaining shares
  and downward stress. The result is simple arithmetic, never an order.
- Import validates the supported shape and internal count/coverage/sector consistency, not authenticity. Use the existing
  `market-scan --verify` with original inputs on the desktop for exact
  verification. Timestamp and historical/source limitations remain visible.
- No account connection, market subscription, network model calls, trading,
  background alerts, report uploads, or automatic holdings persistence.
- Native Android runtime validation and whole-market realtime feeds are separate
  acceptance gates. Do not claim real-time coverage without a verified feed;
  leave desktop originals and existing versions intact.

## Android APK candidate

The native Java WebView host in `packaging/android` bundles the same UI locally.
It uses only the system file picker, an explicit allowlist of bundled asset
paths, no native JS bridge and no INTERNET permission. Minimum Android 8
(API 26). The browser PWA and native wrapper share the exact report renderer.
Run `bash packaging/android/build-preview.sh <new-directory>` on a Linux host
with Android 35 platform and build-tools 35.0.0, JDK, zip and unzip.
The script creates a disposable testing signature. This is not a production
signing key or Play Store release; installing later previews with distinct
keys may require uninstalling the previous preview. No user data is bundled.
The build verifies every bundled UI file and the actual launcher icon against the approved source, checks for zero requested permissions, verifies the disposable signature, and records the APK SHA-256. These package checks are not proof of actual handset behavior; the separate emulator smoke marks its own tested scope.

For the authenticated online research browser interface instead, see [Online gateway](ONLINE_GATEWAY.md). It is not the offline APK shell.
