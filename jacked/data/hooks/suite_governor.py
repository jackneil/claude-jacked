#!/usr/bin/env python3
"""PreToolUse hook: a subagent runs the tests of its change, not the whole suite.

Several sessions and their subagents on one machine each start a full test
suite, and the machine stalls. The behavior rule already says that a subagent
runs targeted tests and the main session runs the full suite once, at the
end; on one machine, subagents still ran about 7 hours of full suites over a
minute in three months. This hook enforces the rule in one place.

It denies a Bash or PowerShell call only when all of these hold:

- the call comes from a subagent (the hook input has ``agent_id``; the main
  session never has it, so the main loop is never blocked);
- a command segment starts a test runner (``jacked.testdiet.runners``) whose
  run, as typed, is the whole suite of its repository, or that runs as a
  ``jacked tests run --kind full`` gate.

A command the hook cannot read is allowed: a miss costs one full suite that
the main session's gate runs anyway, and a wrong refusal blocks real work.
``jacked tests affected -- CMD`` is not a runner to the hook; it refuses a
whole suite itself. The hook only denies, with a fixed reason; no text of the
command reaches the reason. It never rewrites a command. Every
error allows the call: a broken governor must never stop a subagent's tool
calls. Keep the imports at the top to the standard library: when this module
cannot import, the hook shim exits 1 and every call runs, a whole suite too.
Turn it on and off with ``jacked tests governor on|off``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REASON = (
    "jacked test governor: a subagent runs the tests of its own change, not the whole suite. The main session "
    "runs the full suite once, at the end, so parallel agents do not tie up the machine. Run the test files of "
    "the code you changed by name, and the doctests of the modules you changed. jacked tests affected lists the "
    "test files that import or read your change, and jacked tests affected -- CMD (a runner with no test paths) "
    "runs CMD on just those. If "
    "the change needs the whole suite (a test configuration, a conftest or a dependency changed), say so in "
    "your reply to the main session instead of running it."
)


def decide(payload: dict) -> str | None:
    """Return the deny reason for one PreToolUse input, or None to allow it.

    >>> decide({"tool_name": "Bash", "tool_input": {"command": "pytest -n auto"}}) is None
    True
    >>> decide({"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "pytest -n auto"}})[:22]
    'jacked test governor: '
    >>> decide({"agent_id": "a1", "tool_name": "Bash",
    ...         "tool_input": {"command": "pytest tests/unit/test_a.py -q"}}) is None
    True
    >>> decide({"agent_id": "a1", "tool_name": "Bash",
    ...         "tool_input": {"command": "jacked tests run --kind full -- pytest tests/unit/test_a.py"}}) == REASON
    True
    >>> decide({"agent_id": "a1", "tool_name": "Bash",
    ...         "tool_input": {"command": 'git commit -m "jacked tests run --kind full -- pytest"'}}) is None
    True
    >>> decide({"agent_id": "a1", "tool_name": "Read", "tool_input": {"file_path": "x"}}) is None
    True
    """
    if not payload.get("agent_id"):
        return None
    from jacked.testdiet.runners import SHELL_TOOLS, runner_of, segments, wrapper_kind

    command = (payload.get("tool_input") or {}).get("command")
    if payload.get("tool_name") not in SHELL_TOOLS or not isinstance(command, str):
        return None
    from jacked.testdiet.suite_size import is_full_suite, next_cwd, run_folder

    cwd = Path(payload["cwd"]) if isinstance(payload.get("cwd"), str) else None
    for segment in segments(command):
        cwd = next_cwd(segment, cwd)
        found = runner_of(segment)
        if not found:
            continue
        if wrapper_kind(segment) == "full" or is_full_suite(found[0], found[1], run_folder(segment, cwd)):
            return REASON
    return None


def main() -> None:
    """Read the hook input; print a deny decision, or nothing. Never raises, never exits non-zero."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        reason = decide(payload) if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 (fail open: a governor error must never block a tool call)
        return
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
