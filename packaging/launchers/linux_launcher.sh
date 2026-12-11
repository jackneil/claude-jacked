#!/bin/sh
set -eu
# Pure POSIX launcher so bundled runtimes stay independent of host glibc.
SELF=$0
while [ -L "$SELF" ]; do
    TARGET=$(readlink "$SELF")
    case "$TARGET" in
        /*) SELF=$TARGET ;;
        *) SELF=$(dirname "$SELF")/"$TARGET" ;;
    esac
done
BASE_DIR=$(CDPATH='' cd -- "$(dirname "$SELF")/.." && pwd -P)
exec "$BASE_DIR/runtime/bin/python3" -I -m jacked "$@"
