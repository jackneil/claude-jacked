#!/usr/bin/env bash
# Build jacked/data/web/css/tailwind.css with the standalone Tailwind CLI.
#
# The dashboard ships this prebuilt file. It does not compile CSS in the
# browser. Run this script after you change jacked/data/web/tailwind.config.js
# or this script, or after an edit adds or removes a class-like word in a page
# or a script under jacked/data/web (scripts/tailwind_inputs.py defines the
# words; a new lowercase word counts, also in a comment). Then commit the new
# CSS file. tests/unit/test_web_tailwind_build.py fails when the committed
# file is older than its inputs.
#
# The script downloads the CLI into a temporary folder and removes it at the
# end. It refuses to run a CLI whose SHA-256 is not the hash below. It does
# not use npx or npm.
#
# To use a CLI that you downloaded before, set TAILWIND_CLI to its path. The
# script checks that file against the same hashes.
#
# scripts/build_css.sh --fetch-cli <path> only downloads the CLI, checks its
# hash, writes it to <path> and stops. CI uses this to get the pinned CLI for
# the rebuild test.
set -euo pipefail

FETCH_TO=""
if [ "${1:-}" = "--fetch-cli" ]; then
    FETCH_TO="${2:?build_css: --fetch-cli needs a path}"
elif [ $# -gt 0 ]; then
    echo "build_css: unknown argument: $1" >&2
    exit 1
fi

VERSION="3.4.17"

# The SHA-256 of each release asset, copied from the sha256sums.txt file of the
# official release:
# https://github.com/tailwindlabs/tailwindcss/releases/tag/v3.4.17
SHA_MACOS_ARM64="a1d0c7985759accca0bf12e51ac1dcbf0f6cf2fffb62e6e0f62d091c477a10a3"
SHA_MACOS_X64="6cbdad74be776c087ffa5e9a057512c54898f9fe8828d3362212dfe32fc933a3"
SHA_LINUX_ARM64="69b1378b8133192d7d2feb12a116fa12d035594f58db3eff215879e4ad8cf39b"
SHA_LINUX_X64="7d24f7fa191d2193b78cd5f5a42a6093e14409521908529f42d80b11fde1f1d4"
SHA_WINDOWS_X64="67f1c5e3f5a03406a7bf5badf5ada09b79f3ae78ec43450c15f7e983068da346"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEB="$ROOT/jacked/data/web"
CONFIG="$WEB/tailwind.config.js"
OUT="$WEB/css/tailwind.css"

case "$(uname -s)-$(uname -m)" in
    Darwin-arm64) ASSET="tailwindcss-macos-arm64"; SHA="$SHA_MACOS_ARM64" ;;
    Darwin-x86_64) ASSET="tailwindcss-macos-x64"; SHA="$SHA_MACOS_X64" ;;
    Linux-aarch64 | Linux-arm64) ASSET="tailwindcss-linux-arm64"; SHA="$SHA_LINUX_ARM64" ;;
    Linux-x86_64) ASSET="tailwindcss-linux-x64"; SHA="$SHA_LINUX_X64" ;;
    MINGW*-x86_64 | MSYS*-x86_64 | CYGWIN*-x86_64) ASSET="tailwindcss-windows-x64.exe"; SHA="$SHA_WINDOWS_X64" ;;
    *)
        echo "build_css: no pinned Tailwind CLI for $(uname -s) $(uname -m)" >&2
        exit 1
        ;;
esac

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | cut -d' ' -f1
    else
        echo "build_css: no sha256sum or shasum on PATH" >&2
        return 1
    fi
}

PYTHON=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        PYTHON="$candidate"
        break
    fi
done
if [ -z "$PYTHON" ]; then
    echo "build_css: no python3 or python on PATH" >&2
    exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if [ -n "${TAILWIND_CLI:-}" ]; then
    CLI="$TAILWIND_CLI"
    if [ ! -f "$CLI" ]; then
        echo "build_css: TAILWIND_CLI is not a file: $CLI" >&2
        exit 1
    fi
else
    CLI="$TMP/$ASSET"
    URL="https://github.com/tailwindlabs/tailwindcss/releases/download/v$VERSION/$ASSET"
    echo "build_css: download $URL"
    curl -fsSL --proto '=https' --tlsv1.2 -o "$CLI" "$URL"
fi

ACTUAL="$(sha256_of "$CLI")"
if [ "$ACTUAL" != "$SHA" ]; then
    echo "build_css: refused $CLI" >&2
    echo "build_css: its SHA-256 is $ACTUAL, the pin for $ASSET is $SHA" >&2
    exit 1
fi
# Copy the checked bytes, so that the file that runs is the file that was checked.
if [ "$CLI" != "$TMP/$ASSET" ]; then
    cp "$CLI" "$TMP/$ASSET"
    CLI="$TMP/$ASSET"
    if [ "$(sha256_of "$CLI")" != "$SHA" ]; then
        echo "build_css: the copy of the CLI changed" >&2
        exit 1
    fi
fi
chmod +x "$CLI"

if [ -n "$FETCH_TO" ]; then
    cp "$CLI" "$FETCH_TO"
    chmod +x "$FETCH_TO"
    if [ "$(sha256_of "$FETCH_TO")" != "$SHA" ]; then
        rm -f "$FETCH_TO"
        echo "build_css: the fetched CLI changed after its check" >&2
        exit 1
    fi
    echo "build_css: wrote the checked CLI to $FETCH_TO"
    exit 0
fi

# The browser targets for autoprefixer. Safari still needs the -webkit-
# text-decoration longhands: it does not support an unprefixed
# text-decoration-style (https://caniuse.com/text-decoration, note 2), so
# without them the dotted underline of a plan label draws solid. The Play
# runtime kept these prefixes; this query keeps them too.
export BROWSERSLIST="defaults, safari >= 12"
unset BROWSERSLIST_CONFIG BROWSERSLIST_ENV

printf '@tailwind base;\n@tailwind components;\n@tailwind utilities;\n' > "$TMP/input.css"

(cd "$WEB" && "$CLI" --config "$CONFIG" --input "$TMP/input.css" --output "$TMP/tailwind.css")

# The header records the CLI version and a digest of every input. The test
# computes the same digest with the same file, so it sees a stale CSS file
# without the CLI.
DIGEST="$("$PYTHON" -I "$ROOT/scripts/tailwind_inputs.py" "$ROOT")"
if [ -z "$DIGEST" ]; then
    echo "build_css: no input digest" >&2
    exit 1
fi

{
    printf '/*! Generated by scripts/build_css.sh with tailwindcss v%s. Do not edit. inputs-sha256: %s */\n' "$VERSION" "$DIGEST"
    cat "$TMP/tailwind.css"
} > "$TMP/final.css"
mv "$TMP/final.css" "$OUT"
echo "build_css: wrote ${OUT#"$ROOT"/}"
