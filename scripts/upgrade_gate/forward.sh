#!/bin/bash
# The forward upgrade gate (macOS, launchd supervisor): the release tree,
# installed and running under a version below the PyPI release, then each
# real upgrade path to the PyPI release.
#
#   forward.sh <previous_pypi> <release_commit> <toolchain_python>
#
# Why: matrix.sh starts from the previous PyPI release, so the old process of
# each upgrade runs the PREVIOUS release's code. The new release's code that
# runs in the old process of an upgrade (the updater, the preload of
# jacked/mixed_generation.py and every module that preload holds) runs only
# when the new release is the one installed. A target above PyPI cannot test
# it: the #295i guard refuses an upgrade to a version that PyPI does not serve.
# So this gate installs the release tree as <previous_pypi>.dev1 (PEP 440 sorts
# X.Y.Z.dev1 before X.Y.Z) and upgrades it to the real PyPI release.
#
#   <previous_pypi>     the version that PyPI serves as latest now. The gate
#                       refuses any other, because the upgrade goes to it.
#   <release_commit>    the commit to test (git archive: uncommitted edits do
#                       not count).
#   <toolchain_python>  the python of a venv with
#                       .github/requirements/ci-publish.txt installed (the
#                       release gate's "$GATE_TMP/pub/bin/python").
#
# Run it with this machine's own uv on PATH (the uv the product's updater
# finds), not CI's pinned uv. Every refusal comes before the first install
# (exit 64). Then, for the tray path and the cli path: install the .dev1
# wheel, register and restart the service, check that /api/version reports
# .dev1, and run upgrade_gate.sh <path> <previous_pypi> against PyPI. Exit
# code: the number of failures (a path, or the restore after a failed path).
# The machine ends on the PyPI release, which is the right start for the real
# `jacked upgrade` after the publish.
set -u
PREV="${1:-}"; COMMIT="${2:-}"; TOOLPY="${3:-}"
refuse() { echo "REFUSED: $*" >&2; exit 64; }
if [ -z "$PREV" ] || [ -z "$COMMIT" ] || [ -z "$TOOLPY" ]; then
    echo "usage: $0 <previous_pypi> <release_commit> <toolchain_python>" >&2; exit 64
fi
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PORT="${JACKED_PORT:-8321}"
DEV="$PREV.dev1"
running() { curl -s "http://127.0.0.1:$PORT/api/version" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["current"])' 2>/dev/null; }

# Refusals: nothing on this machine changes before all of them pass.
SHA="$(git -C "$REPO" rev-parse --verify --quiet "$COMMIT^{commit}")" || refuse "$COMMIT is not a commit in $REPO"
[ -x "$TOOLPY" ] || refuse "$TOOLPY is not an executable python"
"$TOOLPY" -I -c 'import build, hatchling' 2>/dev/null || refuse "$TOOLPY cannot import build and hatchling (install .github/requirements/ci-publish.txt)"
LATEST="$(curl -fsS --max-time 20 https://pypi.org/pypi/claude-jacked/json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])' 2>/dev/null)"
[ -n "$LATEST" ] || refuse "cannot read the latest claude-jacked version from PyPI"
[ "$LATEST" = "$PREV" ] || refuse "PyPI serves $LATEST, not $PREV; the upgrade goes to the PyPI release, so give $LATEST"
W="$(mktemp -d "${TMPDIR:-/tmp}/jacked-forward-gate.XXXXXX")" || refuse "mktemp failed"
mkdir -p "$W/src" "$W/dist"
git -C "$REPO" archive -o "$W/src.tar" "$SHA" || refuse "git archive of $SHA failed"
tar -xf "$W/src.tar" -C "$W/src" || refuse "cannot unpack $W/src.tar"
"$TOOLPY" -I - "$W/src/jacked/__init__.py" "$DEV" <<'PY' || refuse "cannot set the version in jacked/__init__.py of $SHA"
import re
import sys

path, dev = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
line = re.compile(r'^__version__ = "[^"]+"$', re.MULTILINE)
found = line.findall(text)
if len(found) != 1:
    sys.exit(f"expected one __version__ line, found {len(found)}")
open(path, "w", encoding="utf-8").write(line.sub(f'__version__ = "{dev}"', text))
print(f"{found[0]} -> {dev}")
PY
(cd "$W/src" && "$TOOLPY" -m build --no-isolation --wheel --outdir "$W/dist") > "$W/build.log" 2>&1 || refuse "the wheel build failed (log: $W/build.log)"
ls "$W/dist/claude_jacked-$DEV-"*.whl > /dev/null 2>&1 || refuse "no claude_jacked-$DEV wheel in $W/dist"
echo "forward gate: $SHA as $DEV, upgraded to PyPI $PREV (logs in $W)"

install_dev() {
    (cd / && uv tool install "claude-jacked[tray]==$DEV" --find-links "$W/dist" --force --refresh-package claude-jacked) > "$W/install-$1.log" 2>&1 || { echo "install $DEV: uv tool install failed (log: $W/install-$1.log)"; return 1; }
    jacked install --force > "$W/install-$1-jacked.log" 2>&1 || { echo "install $DEV: jacked install failed (log: $W/install-$1-jacked.log)"; return 1; }
    jacked service restart > "$W/install-$1-restart.log" 2>&1 || { echo "install $DEV: jacked service restart failed (log: $W/install-$1-restart.log)"; return 1; }
    local v=""
    for _ in $(seq 1 30); do v="$(running)"; [ "$v" = "$DEV" ] && break; sleep 1; done
    echo "running before the $1 path: ${v:-none}"
    [ "$v" = "$DEV" ]
}
failed=0
for mode in tray cli; do
    echo "##### $DEV -> $PREV (PyPI), $mode path #####"
    if ! install_dev "$mode"; then echo "RESULT: install of $DEV failed, $mode path not run"; failed=$((failed+1)); continue; fi
    bash "$HERE/upgrade_gate.sh" "$mode" "$PREV" > "$W/gate-$mode.log" 2>&1; rc=$?
    grep -E "^=== before|EXIT:|^PASS|^FAIL|^RESULT" "$W/gate-$mode.log"
    [ "$rc" = 0 ] || failed=$((failed+1))
done
# A failed path can leave the .dev1 build installed: put the PyPI release back.
if [ "$failed" != 0 ] && [ "$(running)" != "$PREV" ]; then
    echo "##### restore PyPI $PREV #####"
    if (cd / && uv tool install "claude-jacked[tray]==$PREV" --force --refresh) > "$W/restore.log" 2>&1 \
        && jacked install --force > "$W/restore-jacked.log" 2>&1 \
        && jacked service restart > "$W/restore-restart.log" 2>&1; then
        echo "restore: claude-jacked $PREV installed and the service restarted"
    else
        echo "RESULT: restore of $PREV failed (logs: $W/restore*.log)"; failed=$((failed+1))
    fi
fi
echo "FORWARD RESULT: $([ $failed = 0 ] && echo "ALL PASS" || echo "$failed FAIL") (logs in $W)"
exit $failed
