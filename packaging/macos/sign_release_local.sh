#!/usr/bin/env bash
set -euo pipefail

# Signs and notarizes the DMG of a PUBLISHED release on a Mac that holds the
# Developer ID certificate, for the time before the release workflow has the
# signing secrets. Nothing secret leaves the Mac: the key stays in the login
# keychain and the notary sign-in is a notarytool keychain profile.
#
#   KIT_NOTARY_PROFILE=<profile> bash sign_release_local.sh <tag> <out-dir> <ci-sha256>
#
# <ci-sha256> is the SHA-256 of Jacked-macos-arm64.dmg as the release workflow
# RUN printed it ("Verify canonical release set" step of that run's log). The
# checksum file on the release page is not enough: whoever can replace a
# release asset can replace that file too, and this script would then put a
# Developer ID signature on their bytes. Nothing from the image is executed
# here for the same reason; run check_dmg.sh --signed on a machine without
# keys (the "Verify a published macOS DMG" workflow) after the upload.
#
# It leaves a signed Jacked-macos-arm64.dmg and a SHA256SUMS.txt with that one
# line replaced in <out-dir>. Upload both to the release.
#
# The keychain refuses a plain SSH session. Over SSH, start this through
# run_in_desktop_session.sh.
TAG=${1:?release tag, e.g. v0.123.0}
OUT=${2:?output directory}
CI_SHA=${3:?SHA-256 of the DMG as the release workflow run printed it}
: "${KIT_NOTARY_PROFILE:?KIT_NOTARY_PROFILE (a notarytool keychain profile) is required}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
ASSET=Jacked-macos-arm64.dmg
BASE="https://github.com/jackneil/claude-jacked/releases/download/$TAG"
VERSION=${TAG#v}

WORK=$(/usr/bin/mktemp -d)
detach() {
  local try
  for try in 1 2 3 4 5; do
    /usr/bin/hdiutil detach "$WORK/mount" >/dev/null 2>&1 && return 0
    /bin/sleep 2
  done
  /usr/bin/hdiutil detach -force "$WORK/mount" >/dev/null 2>&1 || true
}
cleanup() {
  [ -d "$WORK/mount/Jacked.app" ] && detach
  rm -rf "$WORK"
}
trap cleanup EXIT
mkdir -p "$OUT" "$WORK/mount" "$WORK/stage"

fetch() { /usr/bin/curl -fsSL --proto '=https' --proto-redir '=https' -o "$2" "$1"; }
fetch "$BASE/$ASSET" "$WORK/$ASSET"
fetch "$BASE/SHA256SUMS.txt" "$WORK/SHA256SUMS.txt"
ACTUAL=$(/usr/bin/shasum -a 256 "$WORK/$ASSET" | /usr/bin/awk '{print $1}')
[ "$ACTUAL" = "$CI_SHA" ] || {
  echo "The release DMG is not the one the workflow run built (got $ACTUAL). Not signing it." >&2; exit 1;
}

if /usr/bin/xcrun stapler validate "$WORK/$ASSET" >/dev/null 2>&1; then
  echo "The release DMG already carries a notary ticket. Nothing to do."
  exit 0
fi

/usr/bin/hdiutil attach -nobrowse -readonly -mountpoint "$WORK/mount" "$WORK/$ASSET" >/dev/null
/usr/bin/ditto "$WORK/mount/Jacked.app" "$WORK/stage/Jacked.app"
detach

KIT_KEYCHAIN=${KIT_KEYCHAIN:-"$HOME/Library/Keychains/login.keychain-db"} \
  bash "$SCRIPT_DIR/sign_macos.sh" --sign "$WORK/stage" "$OUT/$ASSET"
bash "$SCRIPT_DIR/check_dmg.sh" "$OUT/$ASSET" "$VERSION" --signed --no-run

SIGNED=$(/usr/bin/shasum -a 256 "$OUT/$ASSET" | /usr/bin/awk '{print $1}')
/usr/bin/awk -v name="$ASSET" -v sum="$SIGNED" '$2 == name {print sum "  " name; next} {print}' \
  "$WORK/SHA256SUMS.txt" > "$OUT/SHA256SUMS.txt"
/usr/bin/grep -q "^$SIGNED  $ASSET\$" "$OUT/SHA256SUMS.txt"
echo "This build has require_signature on: an install of it refuses any later release whose DMG is not signed."
echo "SIGNED_RELEASE_READY $OUT/$ASSET $SIGNED"
