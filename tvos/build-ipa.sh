#!/bin/bash
# Builds the app as a file that another tool signs and installs, like atvloadly.
#
#   ./build-ipa.sh [version]
#
# The file is build/WatchHub-tvOS.ipa. It isn't signed, so it holds no Apple account.
set -euo pipefail
cd "$(dirname "$0")"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
version=()
if [ $# -gt 0 ]; then version=(MARKETING_VERSION="$1"); fi

xcodebuild -quiet -project WatchHub.xcodeproj -scheme WatchHub -configuration Release \
  -destination generic/platform=tvOS -derivedDataPath "$work/derived" \
  CODE_SIGNING_ALLOWED=NO ${version[@]+"${version[@]}"} build

mkdir -p build "$work/Payload"
cp -R "$work/derived/Build/Products/Release-appletvos/WatchHub.app" "$work/Payload/"
# Debug symbols name the folders of whoever built it
strip -S -x "$work/Payload/WatchHub.app/WatchHub"
rm -f build/WatchHub-tvOS.ipa
(cd "$work" && zip -qry app.ipa Payload)
mv "$work/app.ipa" build/WatchHub-tvOS.ipa
echo "Built build/WatchHub-tvOS.ipa"
