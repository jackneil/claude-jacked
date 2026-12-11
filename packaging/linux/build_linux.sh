#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "$0")/../.." && pwd -P)
ARCH_TAG=${1:?usage: build_linux.sh <linux-x64|linux-arm64> [out-dir] [version] [wheel-path]}
OUT_DIR=${2:-"$REPO_ROOT/dist/native"}
VERSION=${3:-}
WHEEL_PATH=${4:-}

if [ -z "$VERSION" ]; then
  VERSION=$(python3 "$REPO_ROOT/packaging/build_bundle.py" --print-version)
fi

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
VER_DIR="$STAGE/$VERSION"
mkdir -p "$VER_DIR/bin" "$VER_DIR/share" "$OUT_DIR"

BUILD_ARGS=(
  "$REPO_ROOT/packaging/build_bundle.py"
  --platform "$ARCH_TAG"
  --out "$VER_DIR"
  --version "$VERSION"
  --install-root-rel "../.."
)
if [ -n "$WHEEL_PATH" ]; then
  BUILD_ARGS+=(--wheel "$WHEEL_PATH")
fi
python3 "${BUILD_ARGS[@]}"

cp "$REPO_ROOT/packaging/launchers/linux_launcher.sh" "$VER_DIR/bin/jacked"
chmod 755 "$VER_DIR/bin/jacked"

"$VER_DIR/runtime/bin/python3" -I "$REPO_ROOT/packaging/icons.py" --png "$VER_DIR/share/jacked.png"

TAR_NAME="jacked-${ARCH_TAG}.tar.gz"
tar -C "$STAGE" -czf "$OUT_DIR/$TAR_NAME" "$VERSION"
echo "Built $OUT_DIR/$TAR_NAME"
