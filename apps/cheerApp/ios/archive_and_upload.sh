#!/bin/bash
# CheerApp iOS: archive + upload to App Store Connect / TestFlight ("Cheer App Beta",
# com.guyshachar.cheerapp) with the team's App Store Connect API key - no Xcode GUI account
# needed (same approach as ../../cuckoo/ios/archive_and_upload.sh).
#
# Usage:  ./archive_and_upload.sh
#
# Environment overrides:
#   ASC_KEY_ID / ASC_KEY_ISSUER_ID   API key (default: the team's Admin key used by classX)
#   ASC_KEY_PATH                     default ~/.appstoreconnect/private_keys/AuthKey_<id>.p8
#   SKIP_IOS_BUILD_BUMP=1            keep CURRENT_PROJECT_VERSION in Config/App.xcconfig
set -euo pipefail

print_status() { echo "[***] $*"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
XCCONFIG="${SCRIPT_DIR}/Config/App.xcconfig"
ASC_KEY_ID="${ASC_KEY_ID:-SJKD2BVYMV}"
ASC_KEY_ISSUER_ID="${ASC_KEY_ISSUER_ID:-0b7812e5-a3a5-4ff6-8861-065fcf5cc669}"
ASC_KEY_PATH="${ASC_KEY_PATH:-$HOME/.appstoreconnect/private_keys/AuthKey_${ASC_KEY_ID}.p8}"
[ -f "$ASC_KEY_PATH" ] || { print_status "ERROR: no API key file at $ASC_KEY_PATH"; exit 1; }

read_build() { sed -nE 's/^CURRENT_PROJECT_VERSION = ([0-9]+).*/\1/p' "$XCCONFIG"; }
read_version() { sed -nE 's/^MARKETING_VERSION = ([0-9.]+).*/\1/p' "$XCCONFIG"; }

if [ "${SKIP_IOS_BUILD_BUMP:-}" != "1" ]; then
  current="$(read_build)"
  # Date-based build number (YYYYMMDDNN): first upload of a day is NN=01, later ones count up.
  new=$(( current + 1 > $(date +%Y%m%d)01 ? current + 1 : $(date +%Y%m%d)01 ))
  sed -i '' "s/^CURRENT_PROJECT_VERSION = ${current}/CURRENT_PROJECT_VERSION = ${new}/" "$XCCONFIG"
  print_status "Build number ${current} -> ${new}"
fi

cd "$SCRIPT_DIR"
ARCHIVE_PATH="$HOME/Library/Developer/Xcode/Archives/$(date +%Y-%m-%d)/CheerApp-$(read_version)-$(read_build).xcarchive"
print_status "Archiving CheerApp $(read_version) ($(read_build)) -> $ARCHIVE_PATH"
xcodegen generate
xcodebuild -project CheerApp.xcodeproj -scheme CheerApp -configuration Release \
  -destination "generic/platform=iOS" archive -archivePath "$ARCHIVE_PATH" \
  -allowProvisioningUpdates \
  -authenticationKeyPath "$ASC_KEY_PATH" -authenticationKeyID "$ASC_KEY_ID" -authenticationKeyIssuerID "$ASC_KEY_ISSUER_ID"

print_status "Exporting + uploading to App Store Connect..."
xcodebuild -exportArchive -archivePath "$ARCHIVE_PATH" \
  -exportOptionsPlist Config/ExportOptions.plist \
  -exportPath "${TMPDIR:-/tmp}/CheerApp-export-$(read_build)" \
  -allowProvisioningUpdates \
  -authenticationKeyPath "$ASC_KEY_PATH" -authenticationKeyID "$ASC_KEY_ID" -authenticationKeyIssuerID "$ASC_KEY_ISSUER_ID"

print_status "Uploaded CheerApp $(read_version) ($(read_build)). It appears in TestFlight after Apple finishes processing."
