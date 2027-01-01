#!/bin/bash
# Installs the app on your Apple TV, or renews it. With a free Apple account an app only
# opens for 7 days, so run this again within that time. The app keeps its settings.
#
#   ./install.sh
#
# Needs an Apple account in Xcode, and an Apple TV that is paired in Xcode's Devices window
# and on the same network as this Mac.
# With more than one team or Apple TV, choose with TEAM=<id> or DEVICE=<id>.
set -euo pipefail
cd "$(dirname "$0")"

APP_ID=local.watchhub.tv
BUILD="$HOME/Library/Caches/$APP_ID"
PROFILES="$HOME/Library/Developer/Xcode/UserData/Provisioning Profiles"
mkdir -p "$BUILD"
work=$(mktemp -d)
installed=

fail() {
  echo "$1" >&2
  exit 1
}

# Until the new app is on the Apple TV, the old profile can still be needed
finish() {
  if [ -z "$installed" ]; then
    for file in "$work"/old/*; do
      if [ -f "$file" ]; then mv "$file" "$PROFILES/"; fi
    done
  fi
  rm -rf "$work"
}
trap finish EXIT

# read_profile <file> <key>
read_profile() {
  security cms -D -i "$1" 2>/dev/null | plutil -extract "$2" raw - 2>/dev/null || true
}

local_time() {
  date -j -f "%Y-%m-%dT%H:%M:%S%z" "${1/Z/+0000}" "+%A %-d %B at %H:%M"
}

echo "Looking for the Apple TV…"
if [ -z "${DEVICE:-}" ]; then
  xcrun devicectl list devices --timeout 15 --json-output "$work/devices.json" >/dev/null
  DEVICE=$(/usr/bin/python3 - "$work/devices.json" <<'PY'
import json, sys

for device in json.load(open(sys.argv[1]))["result"]["devices"]:
    hardware, connection = device["hardwareProperties"], device["connectionProperties"]
    if (
        hardware.get("platform") == "tvOS"
        and connection.get("transportType") != "sameMachine"  # a simulator
        and connection.get("pairingState") == "paired"
    ):
        print(hardware["udid"])
PY
  )
fi
[ -n "$DEVICE" ] || fail "No paired Apple TV found. Pair it in Xcode: Window > Devices and Simulators."
[ "$(wc -l <<<"$DEVICE")" -eq 1 ] || fail "More than one Apple TV found. Choose with DEVICE=<id>:
$DEVICE"
# Its details are known without a connection, its apps aren't
xcrun devicectl device info apps --device "$DEVICE" --bundle-id "$APP_ID" --timeout 30 \
  >/dev/null 2>&1 ||
  fail "The Apple TV can't be reached. Turn it on, and connect this Mac to the same network as
the Apple TV. Another network in the same house doesn't work, even if the two can reach each
other: Apple only allows this within one network."

# Xcode keeps using a profile until it expires, so take the old one away
mkdir "$work/old"
known_team=
for file in "$PROFILES"/*.mobileprovision; do
  [ -f "$file" ] || continue
  case $(read_profile "$file" Entitlements.application-identifier) in
  *".$APP_ID")
    known_team=$(read_profile "$file" TeamIdentifier.0)
    mv "$file" "$work/old/"
    ;;
  esac
done

# The team of last time, as another one would make it a different app
TEAM=${TEAM:-$known_team}
if [ -z "$TEAM" ]; then
  TEAM=$(security find-certificate -a -c "Apple Development" -p | /usr/bin/python3 -c '
import re, subprocess, sys

teams = set()
for certificate in re.findall("-----BEGIN.*?END CERTIFICATE-----", sys.stdin.read(), re.S):
    subject = subprocess.run(
        ["openssl", "x509", "-noout", "-subject"], input=certificate, text=True, capture_output=True
    ).stdout
    teams.update(re.findall(r"OU ?= ?(\w+)", subject))
print("\n".join(sorted(teams)))')
fi
[ -n "$TEAM" ] || fail "No Apple account found. Add one in Xcode: Settings > Apple Accounts."
[ "$(wc -l <<<"$TEAM")" -eq 1 ] || fail "More than one team found. Choose with TEAM=<id>:
$TEAM"

echo "Building and signing the app…"
xcodebuild -project WatchHub.xcodeproj -scheme WatchHub -configuration Release \
  -destination generic/platform=tvOS -derivedDataPath "$BUILD" \
  -allowProvisioningUpdates DEVELOPMENT_TEAM="$TEAM" build >"$BUILD/build.log" 2>&1 || {
  grep -E "error:" "$BUILD/build.log" | sort -u | head -5 >&2 || true
  fail "The app could not be built. The whole log is in $BUILD/build.log"
}
app="$BUILD/Build/Products/Release-appletvos/WatchHub.app"

echo "Installing it on the Apple TV…"
xcrun devicectl device install app --device "$DEVICE" "$app" >"$work/install.log" 2>&1 || {
  tail -5 "$work/install.log" >&2
  fail "The app could not be installed."
}
installed=yes
echo "Done. The app opens until $(local_time "$(read_profile "$app/embedded.mobileprovision" ExpirationDate)")."
