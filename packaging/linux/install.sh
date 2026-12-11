#!/bin/sh
set -eu

REPO="${JACKED_REPO:-jackneil/claude-jacked}"
RELEASE_BASE="${JACKED_RELEASE_BASE:-https://github.com/$REPO/releases}"
API_URL="${JACKED_API_LATEST_URL:-https://api.github.com/repos/$REPO/releases/latest}"
INSTALL_ROOT="${JACKED_INSTALL_ROOT:-$HOME/.local/share/jacked}"
BIN_DIR="${JACKED_BIN_DIR:-$HOME/.local/bin}"

sha256_check() {
    expected="$1"
    file="$2"
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum "$file" | awk '{print $1}')
    elif command -v shasum >/dev/null 2>&1; then
        actual=$(shasum -a 256 "$file" | awk '{print $1}')
    else
        echo "jacked installer: sha256sum or shasum is required" >&2
        exit 1
    fi
    [ "$actual" = "$expected" ] || {
        echo "jacked installer: SHA-256 verification failed for $file" >&2
        echo "  expected: $expected" >&2
        echo "  actual:   $actual" >&2
        exit 1
    }
}

fetch_file() {
    url="$1"
    dest="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --proto '=https' --tlsv1.2 "$url" -o "$dest"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$dest" "$url"
    else
        echo "jacked installer: curl or wget is required" >&2
        exit 1
    fi
}

case "$(uname -s)" in
    Linux) ;;
    *)
        echo "jacked installer: this script supports Linux only (use Jacked-Setup.exe on Windows or Jacked-macos-arm64.dmg on macOS)" >&2
        exit 1
        ;;
esac

case "$(uname -m)" in
    x86_64|amd64) ARCH="x64" ;;
    aarch64|arm64) ARCH="arm64" ;;
    *)
        echo "jacked installer: unsupported architecture $(uname -m)" >&2
        exit 1
        ;;
esac

ASSET="jacked-linux-${ARCH}.tar.gz"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

validate_token() {
    case "$1" in
        ""|*..*|*/*|*\\*) return 1 ;;
    esac
    printf '%s' "$1" | grep -Eq "$2"
}

if [ -n "${JACKED_VERSION:-}" ]; then
    CANDIDATE="v${JACKED_VERSION#v}"
    validate_token "$CANDIDATE" '^v[0-9A-Za-z._+-]+$' || {
        echo "jacked installer: invalid JACKED_VERSION: $JACKED_VERSION" >&2
        exit 1
    }
    DL_BASE="$RELEASE_BASE/download/$CANDIDATE"
else
    TAG_JSON="$TMP/latest.json"
    fetch_file "$API_URL" "$TAG_JSON"
    TAG=$(sed -n 's/.*"tag_name":[[:space:]]*"\([^"]*\)".*/\1/p' "$TAG_JSON" | head -n1)
    validate_token "$TAG" '^v[0-9A-Za-z._+-]+$' || {
        echo "jacked installer: invalid or missing release tag" >&2
        exit 1
    }
    DL_BASE="$RELEASE_BASE/download/$TAG"
fi

SUMS_FILE="$TMP/SHA256SUMS.txt"
TAR_FILE="$TMP/$ASSET"
echo "Downloading $ASSET and SHA256SUMS.txt..."
fetch_file "$DL_BASE/SHA256SUMS.txt" "$SUMS_FILE"
fetch_file "$DL_BASE/$ASSET" "$TAR_FILE"

EXPECTED_HASH=$(awk -v f="$ASSET" '$2 == f || $2 == "*" f {print $1; exit}' "$SUMS_FILE")
[ -n "$EXPECTED_HASH" ] || { echo "jacked installer: $ASSET not listed in SHA256SUMS.txt" >&2; exit 1; }
sha256_check "$EXPECTED_HASH" "$TAR_FILE"

EXTRACT="$TMP/extract"
mkdir -p "$EXTRACT"
tar -xzf "$TAR_FILE" -C "$EXTRACT"
VER_SUBDIR=$(ls "$EXTRACT" | head -n1)
validate_token "$VER_SUBDIR" '^[0-9A-Za-z._+-]+$' && [ -f "$EXTRACT/$VER_SUBDIR/jacked-bundle.json" ] || {
    echo "jacked installer: malformed archive (missing jacked-bundle.json)" >&2
    exit 1
}

echo "Running isolated preflight check for v$VER_SUBDIR..."
"$EXTRACT/$VER_SUBDIR/runtime/bin/python3" -I -m jacked service preflight --timeout 120

mkdir -p "$INSTALL_ROOT/versions" "$BIN_DIR"
DEST_VER="$INSTALL_ROOT/versions/$VER_SUBDIR"
rm -rf "$DEST_VER"
mv "$EXTRACT/$VER_SUBDIR" "$DEST_VER"

TMP_LINK="$INSTALL_ROOT/.current.tmp.$$"
ln -s "versions/$VER_SUBDIR" "$TMP_LINK"
mv -Tf "$TMP_LINK" "$INSTALL_ROOT/current"

ln -sf "$INSTALL_ROOT/current/bin/jacked" "$BIN_DIR/jacked"
"$BIN_DIR/jacked" install --force

if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || [ -d "$HOME/.local/share/applications" ]; then
    APP_DIR="$HOME/.local/share/applications"
    mkdir -p "$APP_DIR"
    cat > "$APP_DIR/jacked.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Jacked
Comment=Multi-account manager and dashboard for AI coding tools
Exec=$BIN_DIR/jacked _app_launch
Icon=$INSTALL_ROOT/current/share/jacked.png
Terminal=false
Categories=Development;Utility;
EOF
fi

echo "Installed jacked v$VER_SUBDIR to $DEST_VER"
case ":${PATH}:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Add $BIN_DIR to PATH: export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac
