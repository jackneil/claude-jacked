#!/usr/bin/env bash
set -euo pipefail

# Runs one command inside the logged-in desktop session of this Mac and waits
# for it, printing its output and returning its exit code.
#
# macOS keeps the login keychain away from a plain SSH session ("User
# interaction is not allowed"), so codesign and notarytool fail there. A
# launchd job in the gui domain runs where the keychain is unlocked. The Mac
# must be logged in at its screen. The job is removed when it ends.
#
#   bash run_in_desktop_session.sh <timeout-seconds> <command> [args...]
LIMIT=${1:?timeout in seconds}
shift
[ "$#" -gt 0 ] || { echo "Usage: $0 <timeout-seconds> <command> [args...]" >&2; exit 2; }

LABEL="ai.hank.jacked.desktop-job.$$"
WORK=$(/usr/bin/mktemp -d)
LOG="$WORK/output.log"
DONE="$WORK/exit-code"
JOB="$WORK/job.sh"
PLIST="$WORK/$LABEL.plist"
DOMAIN="gui/$(/usr/bin/id -u)"
cleanup() {
  /bin/launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# The command travels as shell-quoted words, so spaces and quotes survive.
{
  echo '#!/bin/bash'
  printf 'export PATH=%q\n' "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
  for name in KIT_NOTARY_PROFILE KIT_KEYCHAIN KIT_SIGN_IDENTITY APPLE_KEYCHAIN_PROFILE; do
    if [ -n "${!name:-}" ]; then printf 'export %s=%q\n' "$name" "${!name}"; fi
  done
  printf 'cd %q\n' "$PWD"
  printf '%q ' "$@"
  printf '> %q 2>&1\n' "$LOG"
  printf 'echo $? > %q\n' "$DONE"
} > "$JOB"
/bin/chmod 700 "$JOB"

/bin/cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$LABEL</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$JOB</string></array>
<key>RunAtLoad</key><true/>
<key>ProcessType</key><string>Interactive</string>
</dict></plist>
EOF

/bin/launchctl bootstrap "$DOMAIN" "$PLIST"
SHOWN=0
END=$(( $(/bin/date +%s) + LIMIT ))
while [ ! -s "$DONE" ]; do
  if [ "$(/bin/date +%s)" -ge "$END" ]; then
    [ -f "$LOG" ] && /usr/bin/tail -c +$((SHOWN + 1)) "$LOG"
    echo "The desktop-session job did not finish in $LIMIT seconds." >&2
    exit 124
  fi
  if [ -f "$LOG" ]; then
    SIZE=$(/usr/bin/stat -f %z "$LOG")
    if [ "$SIZE" -gt "$SHOWN" ]; then
      # The log can grow between the two reads; a closed pipe is not a failure.
      /usr/bin/tail -c +$((SHOWN + 1)) "$LOG" | /usr/bin/head -c $((SIZE - SHOWN)) || true
      SHOWN=$SIZE
    fi
  fi
  /bin/sleep 2
done
[ -f "$LOG" ] && /usr/bin/tail -c +$((SHOWN + 1)) "$LOG"
exit "$(/bin/cat "$DONE")"
