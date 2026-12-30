#!/usr/bin/env bash
# Build a signed-for-testing APK using a fresh, disposable preview key.
# No production signing identity, external dependencies or release publishing.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
out="${1:?provide an empty output directory path}"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
test -n "$sdk"
tools="$sdk/build-tools/35.0.0"
platform="$sdk/platforms/android-35/android.jar"
test -f "$platform"
test -x "$tools/aapt2"
test ! -e "$out"
mkdir "$out"
out="$(cd "$out" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/res/drawable-nodpi" "$work/assets" "$work/classes" "$work/dex"
cp "$root/src/evoquant/mobile_app/icon-192.png" "$work/res/drawable-nodpi/evoquant_icon.png"
for item in index.html style.css app.js manifest.webmanifest icon-192.png icon-512.png; do
  cp "$root/src/evoquant/mobile_app/$item" "$work/assets/$item"
done
"$tools/aapt2" compile --no-crunch --dir "$work/res" -o "$work/res.zip"
"$tools/aapt2" link -I "$platform" --manifest "$root/packaging/android/AndroidManifest.xml" \
  -A "$work/assets" -R "$work/res.zip" --auto-add-overlay -o "$work/resources.apk"
javac -source 8 -target 8 -classpath "$platform" -d "$work/classes" "$root/packaging/android/MainActivity.java"
jar cf "$work/classes.jar" -C "$work/classes" .
"$tools/d8" --min-api 26 --lib "$platform" --output "$work/dex" "$work/classes.jar"
cp "$work/resources.apk" "$work/unsigned.apk"
(cd "$work/dex" && zip -q "$work/unsigned.apk" classes.dex)
"$tools/zipalign" -f -p 4 "$work/unsigned.apk" "$work/aligned.apk"
keytool -genkeypair -keystore "$work/preview.jks" -storepass android -keypass android \
  -alias evoquant-preview -keyalg RSA -keysize 2048 -validity 365 -dname "CN=EvoQuant Preview,O=Development,C=US"
"$tools/apksigner" sign --ks "$work/preview.jks" --ks-key-alias evoquant-preview \
  --ks-pass pass:android --key-pass pass:android --out "$out/EvoQuant-Android-preview.apk" "$work/aligned.apk"
"$tools/apksigner" verify --verbose --print-certs "$out/EvoQuant-Android-preview.apk" > "$out/signature.txt"
"$tools/aapt2" dump badging "$out/EvoQuant-Android-preview.apk" > "$out/manifest.txt"
"$tools/aapt2" dump permissions "$out/EvoQuant-Android-preview.apk" > "$out/permissions.txt"
# Fail on any requested permission, not only INTERNET.
! grep -q '^uses-permission' "$out/permissions.txt"
grep -q "application-icon-.*evoquant_icon.png" "$out/manifest.txt"
python3 "$root/packaging/android/verify_preview.py" --source "$root" \
  --apk "$out/EvoQuant-Android-preview.apk" --receipt "$out/package-receipt.json"
unzip -t "$out/EvoQuant-Android-preview.apk"
(cd "$out" && sha256sum EvoQuant-Android-preview.apk > SHA256SUMS.txt)
