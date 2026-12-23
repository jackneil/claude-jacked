#!/usr/bin/env bash
set -euo pipefail

# Apple tools only (zero Python/pip/uv) so signing jobs run with minimal attack surface.
MODE=${1:---adhoc}
APP_STAGE=${2:?app stage dir containing Jacked.app}
DMG_OUT=${3:?output dmg path}
DMG_VOLNAME=${4:-Jacked}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
APP="$APP_STAGE/Jacked.app"
ENTITLEMENTS="$SCRIPT_DIR/entitlements.plist"
MARKER="$APP/Contents/Resources/jacked-bundle.json"
PINS="$SCRIPT_DIR/../../jacked/native_update/__init__.py"

[ -d "$APP" ] || { echo "Missing $APP" >&2; exit 1; }
chmod -R u+w "$APP"
mkdir -p "$(dirname "$DMG_OUT")"

# The volume holds Jacked.app beside a shortcut to /Applications, so the app
# can be dragged across. The self-updater reads Jacked.app at the volume root
# (jacked/native_update/staging.py), so it stays there.
SCRATCH=$(/usr/bin/mktemp -d)
trap 'rm -rf "$SCRATCH"' EXIT
build_dmg() {
  local root="$SCRATCH/volume"
  rm -rf "$root"
  mkdir "$root"
  /usr/bin/ditto "$APP" "$root/Jacked.app"
  /bin/ln -s /Applications "$root/Applications"
  rm -f "$DMG_OUT"
  /usr/bin/hdiutil create -volname "$DMG_VOLNAME" -srcfolder "$root" -ov -format UDZO "$DMG_OUT"
  rm -rf "$root"
}

if [ "$MODE" = "--adhoc" ]; then
  /usr/bin/codesign --force --deep --sign - "$APP"
  build_dmg
  exit 0
fi

if [ "$MODE" != "--sign" ]; then
  echo "Usage: $0 [--sign|--adhoc] <app-stage-dir> <dmg-out> [volume-name]" >&2
  exit 2
fi

: "${KIT_KEYCHAIN:?KIT_KEYCHAIN required for --sign}"
if [ -z "${KIT_SIGN_IDENTITY:-}" ]; then
  KIT_SIGN_IDENTITY=$(/usr/bin/security find-identity -v -p codesigning "$KIT_KEYCHAIN" | /usr/bin/awk -F'"' '/Developer ID Application/ {print $2; exit}')
fi
: "${KIT_SIGN_IDENTITY:?KIT_SIGN_IDENTITY could not be resolved from $KIT_KEYCHAIN}"

# Notary sign-in, first one set wins: a notarytool keychain profile (a Mac
# that signs by hand), an App Store Connect API key, or an Apple ID with an
# app-specific password.
if [ -n "${KIT_NOTARY_PROFILE:-}" ]; then
  NOTARY_AUTH=(--keychain-profile "$KIT_NOTARY_PROFILE")
elif [ -n "${KIT_NOTARY_KEY:-}" ]; then
  : "${KIT_NOTARY_KEY_ID:?KIT_NOTARY_KEY_ID required with KIT_NOTARY_KEY}"
  : "${KIT_NOTARY_ISSUER:?KIT_NOTARY_ISSUER required with KIT_NOTARY_KEY}"
  NOTARY_AUTH=(--key "$KIT_NOTARY_KEY" --key-id "$KIT_NOTARY_KEY_ID" --issuer "$KIT_NOTARY_ISSUER")
elif [ -n "${KIT_APPLE_ID:-}" ]; then
  : "${KIT_APPLE_PASSWORD:?KIT_APPLE_PASSWORD (app-specific password) required with KIT_APPLE_ID}"
  : "${KIT_APPLE_TEAM_ID:?KIT_APPLE_TEAM_ID required with KIT_APPLE_ID}"
  NOTARY_AUTH=(--apple-id "$KIT_APPLE_ID" --password "$KIT_APPLE_PASSWORD" --team-id "$KIT_APPLE_TEAM_ID")
else
  echo "Notarization needs KIT_NOTARY_PROFILE, or KIT_NOTARY_KEY (+ _KEY_ID, _ISSUER), or KIT_APPLE_ID (+ KIT_APPLE_PASSWORD, KIT_APPLE_TEAM_ID)." >&2
  exit 1
fi

# The installed app refuses an update that this pin does not match
# (jacked/native_update/verify.py), so a build signed by another team must
# never ship.
TEAM_ID=$(/usr/bin/sed -n 's/^MAC_TEAM_ID = "\(.*\)"$/\1/p' "$PINS")
BUNDLE_ID=$(/usr/bin/sed -n 's/^MAC_BUNDLE_ID = "\(.*\)"$/\1/p' "$PINS")
: "${TEAM_ID:?could not read MAC_TEAM_ID from $PINS}"
: "${BUNDLE_ID:?could not read MAC_BUNDLE_ID from $PINS}"

# Flip require_signature to true before sealing the bundle signature (zero Python).
if [ -f "$MARKER" ]; then
  /usr/bin/sed -i '' 's/"require_signature": false/"require_signature": true/' "$MARKER"
  /usr/bin/grep -q '"require_signature": true' "$MARKER"
fi

# Sign all nested Mach-O binaries bottom-up before signing the outer bundle.
while IFS= read -r -d '' bin; do
  file_info=$(/usr/bin/file -b "$bin")
  if printf '%s' "$file_info" | /usr/bin/grep -q "Mach-O.*executable"; then
    /usr/bin/codesign --force --sign "$KIT_SIGN_IDENTITY" --keychain "$KIT_KEYCHAIN" \
      --options runtime --timestamp --entitlements "$ENTITLEMENTS" "$bin"
  elif printf '%s' "$file_info" | /usr/bin/grep -q "Mach-O"; then
    /usr/bin/codesign --force --sign "$KIT_SIGN_IDENTITY" --keychain "$KIT_KEYCHAIN" \
      --options runtime --timestamp "$bin"
  fi
done < <(find "$APP/Contents/Resources" "$APP/Contents/MacOS" -type f -print0)

/usr/bin/codesign --force --sign "$KIT_SIGN_IDENTITY" --keychain "$KIT_KEYCHAIN" \
  --options runtime --timestamp --entitlements "$ENTITLEMENTS" "$APP"
/usr/bin/codesign --verify --deep --strict "$APP"
/usr/bin/codesign --verify -R "=identifier \"$BUNDLE_ID\" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"$TEAM_ID\"" "$APP" || {
  echo "Signed app does not match the updater pin ($BUNDLE_ID, team $TEAM_ID). Wrong certificate?" >&2
  exit 1
}

build_dmg
/usr/bin/codesign --force --sign "$KIT_SIGN_IDENTITY" --keychain "$KIT_KEYCHAIN" --timestamp "$DMG_OUT"

# notarytool can exit 0 on a rejected submission, so read the status, and
# print Apple's log on anything but Accepted.
NOTARY_RESULT="$SCRATCH/notary.plist"
/usr/bin/xcrun notarytool submit "$DMG_OUT" "${NOTARY_AUTH[@]}" --wait --output-format plist > "$NOTARY_RESULT" || true
NOTARY_ID=$(/usr/libexec/PlistBuddy -c "Print :id" "$NOTARY_RESULT" 2>/dev/null || true)
NOTARY_STATUS=$(/usr/libexec/PlistBuddy -c "Print :status" "$NOTARY_RESULT" 2>/dev/null || true)
if [ "$NOTARY_STATUS" != "Accepted" ]; then
  echo "Notarization did not pass (status: ${NOTARY_STATUS:-no answer})." >&2
  if [ -n "$NOTARY_ID" ]; then
    /usr/bin/xcrun notarytool log "$NOTARY_ID" "${NOTARY_AUTH[@]}" >&2 || true
  fi
  exit 1
fi

/usr/bin/xcrun stapler staple "$DMG_OUT"
/usr/bin/xcrun stapler validate "$DMG_OUT"
/usr/sbin/spctl -a -t open --context context:primary-signature "$DMG_OUT"
echo "Signed, notarized, and verified $DMG_OUT"
