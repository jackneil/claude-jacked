#!/usr/bin/env python3
"""QA suggestion Stop hook for Claude Code.

Detects UI file changes in the current session and suggests running /qa.
Fires on Stop events only. Uses a temp file for per-session dedup.

Fire-and-forget: runs in a daemon thread so the hook returns quickly.

Runtime-portable: the same script backs Claude Code and Codex. Pass
`--runtime codex` (the Codex installer wires this into its hooks.json) so the
suggestion reads `$qa` (the Codex skill invocation) instead of `/qa`.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from jacked.findbin import require_bin
from jacked.git_guard import GIT_CONFIG_OVERRIDE_ARGS, Capture, guarded_git_env, run_git
from jacked.subagent import is_subagent

logger = logging.getLogger(__name__)

DEDUP_DIR = "/tmp"

UI_EXTENSIONS = frozenset(
    {
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".css",
        ".scss",
        ".less",
        ".html",
        ".vue",
        ".svelte",
        ".erb",
        ".jinja",
        ".jinja2",
    }
)

EXCLUDED_DIRS = frozenset(
    {"node_modules", "dist", "build", "__pycache__"}
)


def _has_ui_changes(files: list[str]) -> bool:
    """Check if any files are UI-related and not in excluded dirs.

    >>> _has_ui_changes(["src/app.js"])
    True
    >>> _has_ui_changes(["server.py"])
    False
    >>> _has_ui_changes(["node_modules/react/index.js"])
    False
    >>> _has_ui_changes([])
    False
    """
    for f in files:
        parts = f.split("/")
        # Check excluded directories
        if any(p in EXCLUDED_DIRS for p in parts):
            continue
        # Check test files
        basename = parts[-1] if parts else f
        if ".test." in basename or ".spec." in basename:
            continue
        # Check extension
        _, ext = os.path.splitext(basename)
        if ext in UI_EXTENSIONS:
            return True
    return False


def _get_changed_files(cwd: str) -> list[str]:
    """Get list of changed files (staged + unstaged) via git diff.

    Falls back to --cached when HEAD doesn't exist (zero-commit repos).

    The checkout can be untrusted, so the reads go through ``jacked.git_guard``:
    its ``-c`` overrides, ``GIT_OPTIONAL_LOCKS=0``, every filter driver turned
    off, and no look inside a submodule. When the filter drivers cannot be
    read, no diff runs and the list is empty. The diff output is read up to
    ``git_guard.OUTPUT_LIMIT`` bytes (about 20,000 paths). A longer list
    keeps its complete lines, and the cut goes to the DEBUG log.

    >>> # Returns empty list on error
    >>> _get_changed_files("/nonexistent")
    []
    """
    try:
        git = require_bin("git")
        env = guarded_git_env(git, cwd, timeout=5)
        if env is None:
            return []

        def diff(*rev: str) -> Capture | None:
            out = Capture()
            code = run_git(
                [git, *GIT_CONFIG_OVERRIDE_ARGS, "diff", "--name-only", "--no-ext-diff",
                 "--ignore-submodules=dirty", *rev],
                name="diff", env=env, timeout=5, consumer=out, cwd=cwd,
            )
            return out if out.truncated or code == 0 else None

        out = diff("HEAD")
        if out is None:
            # HEAD may not exist (a fresh repo with no commits): try the staged files
            out = diff("--cached")
            if out is None:
                return []
        text = bytes(out.data).decode("utf-8", errors="replace")
        if out.truncated:
            text = text.rpartition("\n")[0]  # the cut line is not a whole path
            logger.debug("qa suggest: the changed-file list was cut at %d bytes", out.limit)
        return [f for f in text.strip().splitlines() if f]
    except (subprocess.TimeoutExpired, OSError):
        return []


def _should_suggest(session_id: str, cwd: str, dedup_path: Path, payload: dict | None = None) -> bool:
    """Determine if we should suggest /qa for this session.

    Returns False if:
    - No .git directory in cwd
    - Running as a subagent (``payload``, the hook input, says so: see ``jacked.subagent``)
    - Already suggested this session (dedup file exists)
    - No UI file changes detected

    >>> _should_suggest("test", "/nonexistent", Path("/tmp/test-dedup"))
    False
    """
    # Early-exit: no git repo
    git_dir = Path(cwd) / ".git"
    if not git_dir.exists():
        return False

    # Suppress for subagents
    if is_subagent(payload):
        return False

    # Atomic dedup check — if file already exists, we already suggested
    if dedup_path.exists():
        return False

    # Check for UI changes
    files = _get_changed_files(cwd)
    if not _has_ui_changes(files):
        return False

    return True


def _mark_suggested(dedup_path: Path) -> bool:
    """Atomically create dedup marker file. Returns True if created.

    Uses O_CREAT | O_EXCL for kernel-level atomicity.

    >>> import tempfile; p = Path(tempfile.mktemp())
    >>> _mark_suggested(p)
    True
    >>> _mark_suggested(p)
    False
    """
    try:
        fd = os.open(str(dedup_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except (FileExistsError, FileNotFoundError, OSError):
        return False


def _suggestion_message(runtime: str) -> str:
    """Build the QA-suggestion systemMessage for the given runtime.

    Codex has no `/qa` slash command; skills there are invoked as `$qa`. Claude
    Code keeps the `/qa` form. Any unrecognized runtime falls back to Claude.

    >>> "/qa" in _suggestion_message("claude")
    True
    >>> "$qa" in _suggestion_message("codex")
    True
    >>> "/qa" in _suggestion_message("codex")
    False
    """
    if runtime == "codex":
        return (
            "UI files were modified in this session. "
            "Run the $qa skill to browser-test the changes "
            "(or pass the app URL as its argument)."
        )
    if runtime == "antigravity":
        return (
            "UI files were modified in this session. "
            "Run the /qa skill to browser-test the changes, "
            "or /qa <url> to specify the app URL."
        )
    return (
        "UI files were modified in this session. "
        "Run /qa to browser-test the changes, "
        "or /qa <url> to specify the app URL."
    )


def _parse_runtime(argv=None) -> str:
    """Parse the optional `--runtime` flag (default 'claude').

    Tolerant of unknown extra argv (the `jacked _hook` shim may forward stray
    tokens) and never crashes the hook: an unrecognized value falls back to
    'claude'. Only 'codex' and 'antigravity' switch the runtime.

    >>> _parse_runtime(["--runtime", "codex"])
    'codex'
    >>> _parse_runtime(["--runtime", "antigravity"])
    'antigravity'
    >>> _parse_runtime([])
    'claude'
    >>> _parse_runtime(["--runtime", "nonsense"])
    'claude'
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--runtime", default="claude")
    try:
        args, _ = parser.parse_known_args(argv)
    except SystemExit:
        return "claude"
    if args.runtime in ("codex", "antigravity"):
        return args.runtime
    return "claude"


def _emit_antigravity_noop(runtime: str) -> None:
    if runtime == "antigravity":
        print("{}", flush=True)


def _handle_stop(session_id: str, cwd: str, runtime: str = "claude", payload: dict | None = None):
    """Handle a Stop / PostInvocation event: check for UI changes and emit suggestion."""
    dedup_path = Path(DEDUP_DIR) / f"jacked-qa-{session_id}"

    if not _should_suggest(session_id, cwd, dedup_path, payload):
        _emit_antigravity_noop(runtime)
        return

    # Atomically mark as suggested (race-safe)
    if not _mark_suggested(dedup_path):
        _emit_antigravity_noop(runtime)
        return

    msg = _suggestion_message(runtime)
    if runtime == "antigravity":
        output = {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {"user_markdown": msg},
                    }
                }
            ]
        }
    else:
        output = {"systemMessage": msg}
    print(json.dumps(output), flush=True)


def main(argv=None):
    """Read hook input from stdin, dispatch in fire-and-forget thread.

    `argv` carries the hook's command-line args (the `jacked _hook qa_suggest
    [--runtime codex]` shim forwards them); it defaults to sys.argv[1:].

    >>> # main() reads stdin — structure is tested via TestMainEndToEnd
    """
    runtime = _parse_runtime(argv)
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            _emit_antigravity_noop(runtime)
            return
        data = json.loads(raw)
    except (json.JSONDecodeError, OSError):
        _emit_antigravity_noop(runtime)
        return

    event = data.get("hookEventName") or data.get("hook_event_name", "")
    session_id = data.get("conversationId") or data.get("session_id", "")
    cwd = data.get("cwd", "")

    valid_event = event in ("PostInvocation", "Stop") if runtime == "antigravity" else event == "Stop"
    if not valid_event or not session_id or not cwd:
        _emit_antigravity_noop(runtime)
        return

    t = threading.Thread(
        target=_handle_stop,
        # agent_id is Claude Code's field; another runtime's payload is not read for it
        args=(session_id, cwd, runtime, data if runtime == "claude" else None),
        daemon=True,
    )
    t.start()
    t.join(timeout=2.0)


if __name__ == "__main__":
    main()
