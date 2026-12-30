#!/usr/bin/env bash
# No credentials, real brokerage access, or Play Store publication.
set -euo pipefail
apk="$(realpath "${1:?provide APK}")"
out="${2:?provide report output path}"
mkdir -p "$out"
out="$(realpath "$out")"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
image="system-images;android-35;google_apis;x86_64"
sdkmanager="$sdk/cmdline-tools/latest/bin/sdkmanager"
avdmanager="$sdk/cmdline-tools/latest/bin/avdmanager"
adb="$sdk/platform-tools/adb"
test -e /dev/kvm
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  sudo setfacl -m "u:$(id -un):rw" /dev/kvm
fi
# GitHub runner includes accepted SDK licenses; install a stated official image.
"$sdkmanager" --install emulator "$image" > "$out/sdk-install.log" 2>&1
echo no | "$avdmanager" create avd --force --name evoquant-smoke --package "$image" > "$out/avd.log" 2>&1
"$sdk/emulator/emulator" -avd evoquant-smoke -no-window -no-audio -no-snapshot -wipe-data \
  -gpu swiftshader_indirect -no-boot-anim > "$out/emulator.log" 2>&1 &
emu=$!
cleanup() {
  "$adb" logcat -d > "$out/logcat.txt" 2>&1 || true
  "$adb" emu kill >/dev/null 2>&1 || true
  kill "$emu" >/dev/null 2>&1 || true
}
trap cleanup EXIT
timeout 240 "$adb" wait-for-device
for i in $(seq 1 120); do
  if [[ "$("$adb" shell getprop sys.boot_completed | tr -d '\r')" == 1 ]]; then break; fi
  sleep 2
done
[[ "$("$adb" shell getprop sys.boot_completed | tr -d '\r')" == 1 ]]
"$adb" shell input keyevent 82
"$adb" install "$apk" | tee "$out/install.txt"
grep -q Success "$out/install.txt"
"$adb" shell am start -W -n io.github.gray2006.evoquant.mobile/.MainActivity | tee "$out/start.txt"
grep -q 'Status: ok' "$out/start.txt"
sleep 5
"$adb" shell pidof io.github.gray2006.evoquant.mobile
"$adb" shell uiautomator dump /sdcard/evoquant-window.xml
"$adb" pull /sdcard/evoquant-window.xml "$out/window.xml"
"$adb" exec-out screencap -p > "$out/market.png"
# A decoded actual UI tree is required, not just package installation.
grep -q '市场观察' "$out/window.xml"
grep -q '导入报告' "$out/window.xml"
# The user-facing file input must open the actual system picker and cancel cleanly.
read -r tap_x tap_y < <(python3 - "$out/window.xml" <<'PYUI'
import re
import sys
import xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
for node in root.iter("node"):
    if "导入报告" not in (node.get("text", ""), node.get("content-desc", "")):
        continue
    values = [int(x) for x in re.findall(r"\d+", node.get("bounds", ""))]
    if len(values) == 4 and values[2] > values[0] and values[3] > values[1]:
        print((values[0] + values[2]) // 2, (values[1] + values[3]) // 2)
        break
else:
    raise SystemExit("Native import control not found")
PYUI
)
"$adb" shell input tap "$tap_x" "$tap_y"
for i in $(seq 1 15); do
  "$adb" shell dumpsys activity activities > "$out/picker-activity.txt"
  if grep -Ei 'mResumedActivity.*documentsui|topResumedActivity.*documentsui' "$out/picker-activity.txt"; then break; fi
  sleep 1
done
grep -Ei 'mResumedActivity.*documentsui|topResumedActivity.*documentsui' "$out/picker-activity.txt"
"$adb" shell uiautomator dump /sdcard/evoquant-picker.xml
"$adb" pull /sdcard/evoquant-picker.xml "$out/picker.xml"
"$adb" shell input keyevent 4
sleep 3
"$adb" shell uiautomator dump /sdcard/evoquant-return.xml
"$adb" pull /sdcard/evoquant-return.xml "$out/return.xml"
grep -q '市场观察' "$out/return.xml"
grep -q '尚未导入行情报告' "$out/return.xml"
"$adb" exec-out screencap -p > "$out/picker-return.png"
printf 'PASS: signed preview installed, initial market view rendered, actual Android system picker opened and cancel returned to the viewer on Android API 35 emulator. Report selection and physical phone not tested.\n' > "$out/receipt.txt"
