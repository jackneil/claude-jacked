#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "$0")/../.." && pwd -P)
OUT_DIR=${1:-"$REPO_ROOT/dist/native/mac-stage"}
DMG_OUT=${2:-"$REPO_ROOT/dist/native/Jacked-macos-arm64.dmg"}
VERSION=${3:-}
WHEEL_PATH=${4:-}

if [ -z "$VERSION" ]; then
  VERSION=$(python3 "$REPO_ROOT/packaging/build_bundle.py" --print-version)
fi

rm -rf "$OUT_DIR"
APP="$OUT_DIR/Jacked.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$(dirname "$DMG_OUT")"

BUILD_ARGS=(
  "$REPO_ROOT/packaging/build_bundle.py"
  --platform macos-arm64
  --out "$APP/Contents/Resources"
  --version "$VERSION"
  --install-root-rel "../../.."
)
if [ -n "$WHEEL_PATH" ]; then
  BUILD_ARGS+=(--wheel "$WHEEL_PATH")
fi
python3 "${BUILD_ARGS[@]}"

clang -arch arm64 -mmacosx-version-min=12.0 -O2 -Wall -Wextra -Werror \
  -o "$APP/Contents/MacOS/Jacked" "$REPO_ROOT/packaging/launchers/mac_launcher.c"
if [ ! -e "$APP/Contents/MacOS/jacked" ]; then
  ln -sf Jacked "$APP/Contents/MacOS/jacked"
fi

ICONSET="$OUT_DIR/Jacked.iconset"
"$APP/Contents/Resources/runtime/bin/python3" -I "$REPO_ROOT/packaging/icons.py" --iconset "$ICONSET"
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/Jacked.icns"
rm -rf "$ICONSET"

sed "s/__VERSION__/$VERSION/g" "$REPO_ROOT/packaging/macos/Info.plist.template" > "$APP/Contents/Info.plist"
chmod -R u+w "$APP"
codesign --force --deep --sign - "$APP"
hdiutil create -volname "Jacked $VERSION" -srcfolder "$APP" -ov -format UDZO "$DMG_OUT"
echo "Built macOS app bundle at $APP and DMG at $DMG_OUT"
