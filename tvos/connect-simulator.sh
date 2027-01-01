#!/bin/sh
# Signs the app in the running Apple TV simulator in to Home Assistant, with the access
# token on the clipboard. The token isn't shown, and only kept in the app's keychain.
#
#   ./connect-simulator.sh https://home.example.com
set -eu
if [ $# -ne 1 ]; then
  echo "Usage: $0 <address of Home Assistant>" >&2
  exit 1
fi
# A long-lived access token is three parts of letters and digits, with dots between them
while true; do
  printf 'Copy the access token in Home Assistant, then press Return here. '
  read -r _
  token=$(pbpaste | tr -d '[:space:]')
  printf '%s' "$token" | grep -Eq '^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$' && break
  echo "That isn't an access token. Use the copy button next to it."
done
echo "Found an access token of ${#token} characters on the clipboard."
SIMCTL_CHILD_WATCH_HUB_URL="$1" SIMCTL_CHILD_WATCH_HUB_TOKEN="$token" \
  xcrun simctl launch --terminate-running-process booted local.watchhub.tv >/dev/null
echo "The app is starting. Look at the simulator to see if it connects."
