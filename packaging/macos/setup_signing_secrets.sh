#!/usr/bin/env bash
set -euo pipefail

# Run ONCE on the Mac that holds the Developer ID certificate. It stores the
# signing material as GitHub Actions secrets so every release ships a signed
# and notarized Jacked DMG. Nothing secret is printed or written to disk.
#
#   1. Keychain Access > My Certificates > "Developer ID Application: ..."
#      > right-click > Export > save as a .p12 with a password.
#   2. bash packaging/macos/setup_signing_secrets.sh ~/Desktop/DeveloperID.p12
#   3. Delete the .p12.
#
# Add --kids to store the same certificate for the Jacked Kids repository.
P12=${1:?path to the exported Developer ID .p12}
KIDS=${2:-}
REPO=jackneil/claude-jacked
KIDS_REPO=jackneil/claude-jacked-kids
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
TEAM_ID=$(/usr/bin/sed -n 's/^MAC_TEAM_ID = "\(.*\)"$/\1/p' "$SCRIPT_DIR/../../jacked/native_update/__init__.py")
: "${TEAM_ID:?could not read MAC_TEAM_ID}"

[ -f "$P12" ] || { echo "No such file: $P12" >&2; exit 1; }
command -v gh >/dev/null || { echo "Install the GitHub CLI first: brew install gh" >&2; exit 1; }
gh auth status >/dev/null || { echo "Sign in first: gh auth login" >&2; exit 1; }

read -r -s -p "Password of the .p12: " P12_PASS; echo
export P12_PASS
SUBJECT=$(/usr/bin/openssl pkcs12 -in "$P12" -nokeys -clcerts -passin env:P12_PASS 2>/dev/null \
  | /usr/bin/openssl x509 -noout -subject 2>/dev/null || true)
case "$SUBJECT" in
  *"Developer ID Application"*"$TEAM_ID"*) ;;
  "") echo "Could not open the .p12 with that password." >&2; exit 1 ;;
  *) echo "The .p12 is not a Developer ID Application certificate of team $TEAM_ID:" >&2
     echo "  $SUBJECT" >&2; exit 1 ;;
esac

echo "Notary sign-in. Leave the first answer empty to use an Apple ID instead of an API key."
read -r -p "App Store Connect API key file (.p8): " P8
NOTARY=()
if [ -n "$P8" ]; then
  [ -f "$P8" ] || { echo "No such file: $P8" >&2; exit 1; }
  read -r -p "Key ID: " KEY_ID
  read -r -p "Issuer ID: " ISSUER
  NOTARY=(--key "$P8" --key-id "$KEY_ID" --issuer "$ISSUER")
else
  read -r -p "Apple ID: " APPLE_ID
  read -r -s -p "App-specific password: " APPLE_PASS; echo
  NOTARY=(--apple-id "$APPLE_ID" --password "$APPLE_PASS" --team-id "$TEAM_ID")
fi
/usr/bin/xcrun notarytool history "${NOTARY[@]}" >/dev/null || {
  echo "Apple refused that notary sign-in. Nothing was stored." >&2; exit 1;
}

put() { printf '%s' "$3" | gh secret set "$2" -R "$1" ${4:+--env "$4"}; }
P12_B64=$(/usr/bin/base64 -i "$P12")

put "$REPO" MAC_CERT_P12 "$P12_B64" release
put "$REPO" MAC_CERT_PASS "$P12_PASS" release
if [ -n "$P8" ]; then
  put "$REPO" APPLE_NOTARY_KEY "$(/bin/cat "$P8")" release
  put "$REPO" APPLE_NOTARY_KEY_ID "$KEY_ID" release
  put "$REPO" APPLE_NOTARY_ISSUER "$ISSUER" release
else
  put "$REPO" APPLE_ID "$APPLE_ID" release
  put "$REPO" APPLE_APP_SPECIFIC_PASSWORD "$APPLE_PASS" release
  put "$REPO" APPLE_TEAM_ID "$TEAM_ID" release
fi
gh variable set MAC_SIGNING --body true -R "$REPO"
echo "Stored for $REPO. The next release ships a signed and notarized DMG."

if [ "$KIDS" = "--kids" ]; then
  if [ -n "$P8" ]; then
    echo "Jacked Kids signs with an Apple ID. Run again and leave the API key empty to store it." >&2
    exit 1
  fi
  put "$KIDS_REPO" MAC_CSC_LINK "$P12_B64"
  put "$KIDS_REPO" MAC_CSC_KEY_PASSWORD "$P12_PASS"
  put "$KIDS_REPO" APPLE_ID "$APPLE_ID"
  put "$KIDS_REPO" APPLE_APP_SPECIFIC_PASSWORD "$APPLE_PASS"
  put "$KIDS_REPO" APPLE_TEAM_ID "$TEAM_ID"
  echo "Stored for $KIDS_REPO."
fi
