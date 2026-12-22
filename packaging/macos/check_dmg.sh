#!/usr/bin/env bash
set -euo pipefail

# Mounts a built Jacked DMG the way a person would and proves it installs:
# the app and the Applications shortcut are at the volume root, the app runs
# from a copy, and (with --signed) Gatekeeper and the updater pin accept it.
# Needs no signing material, so it can run on a pull request.
DMG=${1:?path to Jacked-macos-arm64.dmg}
EXPECTED_VERSION=${2:?expected version}
SIGNED=${3:-}

WORK=$(/usr/bin/mktemp -d)
MOUNT="$WORK/mount"
mkdir -p "$MOUNT" "$WORK/home"
cleanup() {
  /usr/bin/hdiutil detach -quiet "$MOUNT" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

/usr/bin/hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" "$DMG" >/dev/null

[ -d "$MOUNT/Jacked.app" ] || { echo "DMG has no Jacked.app at its root" >&2; exit 1; }
[ -L "$MOUNT/Applications" ] || { echo "DMG has no Applications shortcut" >&2; exit 1; }
[ "$(/usr/bin/readlink "$MOUNT/Applications")" = "/Applications" ] || {
  echo "Applications shortcut does not point at /Applications" >&2; exit 1;
}

# Drag-install: copy the app out of the read-only volume, then run it there.
/usr/bin/ditto "$MOUNT/Jacked.app" "$WORK/Jacked.app"
APP="$WORK/Jacked.app"
RUNTIME_BIN="$APP/Contents/Resources/runtime/bin/python3"
VERSION_OUT=$(HOME="$WORK/home" "$APP/Contents/MacOS/jacked" --version)
case "$VERSION_OUT" in
  *"$EXPECTED_VERSION"*) ;;
  *) echo "Unexpected version output: $VERSION_OUT" >&2; exit 1 ;;
esac

if [ "$SIGNED" = "--signed" ]; then
  /usr/sbin/spctl -a -t open --context context:primary-signature -vv "$DMG"
  /usr/sbin/spctl -a -t exec -vv "$APP"
  /usr/bin/xcrun stapler validate "$DMG"
  /usr/bin/grep -q '"require_signature": true' "$APP/Contents/Resources/jacked-bundle.json"
  # The check the installed app runs on its next update, from the build itself.
  HOME="$WORK/home" "$RUNTIME_BIN" -I -c '
import sys
from pathlib import Path
from jacked.native_update.verify import verify_macos_app
result = verify_macos_app(Path(sys.argv[1]), require_signature=True)
print(result)
sys.exit(0 if result.ok and result.mode == "codesign" else 1)
' "$APP"
fi

echo "DMG_OK $DMG ($EXPECTED_VERSION${SIGNED:+, signed and notarized})"
