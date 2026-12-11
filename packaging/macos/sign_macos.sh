#!/usr/bin/env bash
set -euo pipefail

# Apple tools only (zero Python/pip/uv) so signing jobs run with minimal attack surface.
MODE=${1:---adhoc}
APP_STAGE=${2:?app stage dir containing Jacked.app}
DMG_OUT=${3:?output dmg path}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
APP="$APP_STAGE/Jacked.app"
ENTITLEMENTS="$SCRIPT_DIR/entitlements.plist"
MARKER="$APP/Contents/Resources/jacked-bundle.json"

[ -d "$APP" ] || { echo "Missing $APP" >&2; exit 1; }
chmod -R u+w "$APP"
mkdir -p "$(dirname "$DMG_OUT")"

if [ "$MODE" = "--adhoc" ]; then
  /usr/bin/codesign --force --deep --sign - "$APP"
  /usr/bin/hdiutil create -volname "Jacked" -srcfolder "$APP" -ov -format UDZO "$DMG_OUT"
  exit 0
fi

if [ "$MODE" != "--sign" ]; then
  echo "Usage: $0 [--sign|--adhoc] <app-stage-dir> <dmg-out>" >&2
  exit 2
fi

: "${KIT_KEYCHAIN:?KIT_KEYCHAIN required for --sign}"
if [ -z "${KIT_SIGN_IDENTITY:-}" ]; then
  KIT_SIGN_IDENTITY=$(/usr/bin/security find-identity -v -p codesigning "$KIT_KEYCHAIN" | /usr/bin/awk -F'"' '/Developer ID Application/ {print $2; exit}')
fi
: "${KIT_SIGN_IDENTITY:?KIT_SIGN_IDENTITY could not be resolved from $KIT_KEYCHAIN}"
: "${KIT_NOTARY_KEY:?KIT_NOTARY_KEY required for --sign}"
: "${KIT_NOTARY_KEY_ID:?KIT_NOTARY_KEY_ID required for --sign}"
: "${KIT_NOTARY_ISSUER:?KIT_NOTARY_ISSUER required for --sign}"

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

rm -f "$DMG_OUT"
/usr/bin/hdiutil create -volname "Jacked" -srcfolder "$APP" -ov -format UDZO "$DMG_OUT"
/usr/bin/codesign --force --sign "$KIT_SIGN_IDENTITY" --keychain "$KIT_KEYCHAIN" --timestamp "$DMG_OUT"

/usr/bin/xcrun notarytool submit "$DMG_OUT" \
  --key "$KIT_NOTARY_KEY" \
  --key-id "$KIT_NOTARY_KEY_ID" \
  --issuer "$KIT_NOTARY_ISSUER" \
  --wait

/usr/bin/xcrun stapler staple "$DMG_OUT"
/usr/bin/xcrun stapler validate "$DMG_OUT"
/usr/sbin/spctl -a -t open --context context:primary-signature "$DMG_OUT"
echo "Signed, notarized, and verified $DMG_OUT"
