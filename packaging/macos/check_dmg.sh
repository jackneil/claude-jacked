#!/usr/bin/env bash
set -euo pipefail

# Mounts a built Jacked DMG the way a person would and proves it installs:
# the app and the Applications shortcut are at the volume root, the app runs
# from a copy, and (with --signed) Gatekeeper and the updater pin accept it.
# Needs no signing material, so it can run on a pull request.
#
#   check_dmg.sh <dmg> <version> [--signed] [--no-run]
#
# --no-run never executes anything from the image. Use it on a machine that
# holds signing keys: the bytes are not trusted enough to run there.
DMG=${1:?path to Jacked-macos-arm64.dmg}
EXPECTED_VERSION=${2:?expected version}
shift 2
SIGNED=""
RUN=1
for flag in "$@"; do
  case "$flag" in
    --signed) SIGNED=1 ;;
    --no-run) RUN="" ;;
    *) echo "Usage: $0 <dmg> <version> [--signed] [--no-run]" >&2; exit 2 ;;
  esac
done
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
PINS="$SCRIPT_DIR/../../jacked/native_update/__init__.py"

WORK=$(/usr/bin/mktemp -d)
MOUNT="$WORK/mount"
mkdir -p "$MOUNT" "$WORK/home"

# Spotlight or XProtect can hold a volume for a moment after a copy.
detach() {
  local try
  for try in 1 2 3 4 5; do
    /usr/bin/hdiutil detach "$MOUNT" >/dev/null 2>&1 && return 0
    /bin/sleep 2
  done
  /usr/bin/hdiutil detach -force "$MOUNT" >/dev/null 2>&1 || true
}
cleanup() {
  [ -d "$MOUNT/Jacked.app" ] && detach
  rm -rf "$WORK"
}
trap cleanup EXIT

# Gatekeeper answers "accepted" for everything when assessments are switched
# off, so the verdict must name its source.
gatekeeper() {
  local verdict
  verdict=$(/usr/sbin/spctl "$@" 2>&1) || { echo "$verdict" >&2; return 1; }
  echo "$verdict"
  case "$verdict" in
    *"source=Notarized Developer ID"*) ;;
    *) echo "Gatekeeper did not name a notarized Developer ID source." >&2; return 1 ;;
  esac
}

/usr/bin/hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" "$DMG" >/dev/null

[ -d "$MOUNT/Jacked.app" ] || { echo "DMG has no Jacked.app at its root" >&2; exit 1; }
[ -L "$MOUNT/Applications" ] || { echo "DMG has no Applications shortcut" >&2; exit 1; }
[ "$(/usr/bin/readlink "$MOUNT/Applications")" = "/Applications" ] || {
  echo "Applications shortcut does not point at /Applications" >&2; exit 1;
}

# Drag-install: copy the app out of the read-only volume.
/usr/bin/ditto "$MOUNT/Jacked.app" "$WORK/Jacked.app"
detach
APP="$WORK/Jacked.app"
RUNTIME_BIN="$APP/Contents/Resources/runtime/bin/python3"
MARKER="$APP/Contents/Resources/jacked-bundle.json"
/usr/bin/grep -q "\"version\": \"$EXPECTED_VERSION\"" "$MARKER" || {
  echo "The bundle marker does not say version $EXPECTED_VERSION" >&2; exit 1;
}

if [ -n "$RUN" ]; then
  VERSION_OUT=$(HOME="$WORK/home" "$APP/Contents/MacOS/jacked" --version)
  case "$VERSION_OUT" in
    *"$EXPECTED_VERSION"*) ;;
    *) echo "Unexpected version output: $VERSION_OUT" >&2; exit 1 ;;
  esac
fi

if [ -n "$SIGNED" ]; then
  /usr/bin/xcrun stapler validate "$DMG"
  /usr/bin/grep -q '"require_signature": true' "$MARKER"
  TEAM_ID=$(/usr/bin/sed -n 's/^MAC_TEAM_ID = "\(.*\)"$/\1/p' "$PINS")
  BUNDLE_ID=$(/usr/bin/sed -n 's/^MAC_BUNDLE_ID = "\(.*\)"$/\1/p' "$PINS")
  : "${TEAM_ID:?could not read MAC_TEAM_ID from $PINS}"
  : "${BUNDLE_ID:?could not read MAC_BUNDLE_ID from $PINS}"
  /usr/bin/codesign --verify --deep --strict "$APP"
  /usr/bin/codesign --verify -R "=identifier \"$BUNDLE_ID\" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"$TEAM_ID\"" "$APP"
  if /usr/sbin/spctl --status 2>&1 | /usr/bin/grep -q "assessments enabled"; then
    gatekeeper -a -t open --context context:primary-signature -vv "$DMG"
    gatekeeper -a -t exec -vv "$APP"
  else
    echo "Gatekeeper assessments are off on this machine; the notary ticket and the pin were checked instead."
  fi
  if [ -n "$RUN" ]; then
    # The installed app's own update step, run by the build itself on its own
    # DMG: mount, copy to the staging name, check the version and the pin. A
    # signed build that this refuses could never be updated.
    HOME="$WORK/home" "$RUNTIME_BIN" -I -c '
import sys
from pathlib import Path
from jacked.native_update.staging import stage_macos_app
apps = Path(sys.argv[3])
apps.mkdir()
staged, _ = stage_macos_app(Path(sys.argv[1]), apps, sys.argv[2], True)
print("the updater accepts", staged.name)
' "$DMG" "$EXPECTED_VERSION" "$WORK/apps"
  fi
fi

if [ -n "$RUN" ]; then
  # Running the app must not change it: a file written into the bundle (a
  # bytecode cache, a log) breaks the seal of the signature on a user's Mac.
  /usr/bin/codesign --verify --deep --strict "$APP" || {
    echo "Running the app changed its own bundle; the signature seal no longer verifies." >&2; exit 1;
  }
fi

echo "DMG_OK $DMG ($EXPECTED_VERSION${SIGNED:+, signed and notarized}${RUN:+, launched, seal intact})"
