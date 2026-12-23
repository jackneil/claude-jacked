#!/usr/bin/env bash
set -euo pipefail

# Run ONCE on the Mac that holds the Developer ID certificate. It stores the
# signing material as GitHub Actions secrets of the `release` environment, so
# every release ships a signed and notarized Jacked DMG. Nothing secret is
# printed or written to disk.
#
#   1. Keychain Access > My Certificates > "Developer ID Application: ..."
#      > right-click > Export > save as a .p12 with a password.
#   2. bash packaging/macos/setup_signing_secrets.sh ~/Desktop/DeveloperID.p12
#   3. Delete the .p12.
#
# Until then, a release is signed by hand with sign_release_local.sh.
P12=${1:?path to the exported Developer ID .p12}
REPO=jackneil/claude-jacked
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
TEAM_ID=$(/usr/bin/sed -n 's/^MAC_TEAM_ID = "\(.*\)"$/\1/p' "$SCRIPT_DIR/../../jacked/native_update/__init__.py")
: "${TEAM_ID:?could not read MAC_TEAM_ID}"

[ -f "$P12" ] || { echo "No such file: $P12" >&2; exit 1; }
command -v gh >/dev/null || { echo "Install the GitHub CLI first: brew install gh" >&2; exit 1; }
gh auth status >/dev/null || { echo "Sign in first: gh auth login" >&2; exit 1; }

read -r -s -p "Password of the .p12: " P12_PASS; echo
# The password reaches openssl through its environment only, and no later child.
SUBJECT=$(P12_PASS="$P12_PASS" /usr/bin/openssl pkcs12 -in "$P12" -nokeys -clcerts -passin env:P12_PASS 2>/dev/null \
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

put() { printf '%s' "$2" | gh secret set "$1" -R "$REPO" --env release; }
# The release prefers an API key when one is stored, so the other sign-in must
# not stay behind: a revoked key would keep winning.
drop() { gh secret delete "$1" -R "$REPO" --env release >/dev/null 2>&1 || true; }

put MAC_CERT_P12 "$(/usr/bin/base64 -i "$P12")"
put MAC_CERT_PASS "$P12_PASS"
if [ -n "$P8" ]; then
  put APPLE_NOTARY_KEY "$(/bin/cat "$P8")"
  put APPLE_NOTARY_KEY_ID "$KEY_ID"
  put APPLE_NOTARY_ISSUER "$ISSUER"
  drop APPLE_ID; drop APPLE_APP_SPECIFIC_PASSWORD; drop APPLE_TEAM_ID
else
  put APPLE_ID "$APPLE_ID"
  put APPLE_APP_SPECIFIC_PASSWORD "$APPLE_PASS"
  put APPLE_TEAM_ID "$TEAM_ID"
  drop APPLE_NOTARY_KEY; drop APPLE_NOTARY_KEY_ID; drop APPLE_NOTARY_ISSUER
fi
# A sign-in that failed to delete would keep winning without a word.
LEFT=$(gh secret list -R "$REPO" --env release | /usr/bin/awk '{print $1}')
if [ -n "$P8" ]; then STALE="APPLE_ID APPLE_APP_SPECIFIC_PASSWORD APPLE_TEAM_ID"
else STALE="APPLE_NOTARY_KEY APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER"; fi
for name in $STALE; do
  if printf '%s\n' "$LEFT" | /usr/bin/grep -qx "$name"; then
    echo "Could not delete the old secret $name. Delete it by hand, then run this again." >&2
    exit 1
  fi
done
gh variable set MAC_SIGNING --body true -R "$REPO"
echo "Stored for $REPO. The next release ships a signed and notarized DMG."
