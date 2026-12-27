#!/usr/bin/env python3
"""SessionStart hook: put a digest of the chain-of-command policy in the context.

The installed ~/.claude/skills/chain-of-command/SKILL.md is the on/off switch.
When it exists and has a body, this hook prints ``DIGEST``: a fixed summary of
the dispatch policy that jacked ships. A SYNCHRONOUS SessionStart hook's stdout
is injected into the session context, so the policy is active from the very
first turn of every new Claude Code session.

The skill body never goes to stdout, also when the installed file is old or
edited by hand. The body is about 10 KB, and Claude Code shows the model only a
2,000-character preview of a hook output over 10,000 characters (#403). The
model loads the full text with /chain-of-command.

Absence of the skill file means the user disabled the feature via the
dashboard's skill toggle: exit 0 printing NOTHING. Every failure path (missing
file, permission error, bad encoding) is silent for the same reason: this hook
must NEVER break a session start.
"""

import json
import sys
from pathlib import Path

# The header of the digest. Kept plain (no em-dashes): a session-start
# injection is an automatic load, so the model must NOT announce it.
PREAMBLE = (
    "=== CHAIN OF COMMAND (jacked, summary) ===\n"
    "This dispatch policy is active for the session. Apply it without announcing it; "
    "the user's instruction wins. Full text: run /chain-of-command."
)

# The injected text. Each figure in it is also in the shipped SKILL.md, and
# tests/unit/test_chain_of_command_hook.py ties the two, so change both.
DIGEST = PREAMBLE + """
- The main loop keeps understanding, plans, dispatch prompts, and judging and verifying what comes back. It never delegates those.
- Before any fan-out, name the /dcr tier and stay inside its agent budget, counting every agent: SMALL at most 4, MEDIUM at most 8, LARGE at most 16.
- Set a model on every dispatch: opus for code, tests and review from a plan; haiku or sonnet for pure locate and sweep; fable only for security audits of our own code and for UI design judgment.
- Set an effort on every Workflow agent: medium to build or review, low to locate.
- Two review waves at most. A wave with a dead agent is incomplete, not clean.
- Agent output is a draft until the main loop reads the diff or runs the gate.
- Before a fan-out of more than 4 agents, run `jacked usage --json --provider claude`; above 60 percent on the tightest window, wait for its reset.
- Targeted tests per milestone; the full suite once per goal, at the end."""


def _skill_path() -> Path:
    """Resolve the chain-of-command SKILL.md path at call time.

    Computed on each call (not a module constant) so tests can redirect it by
    patching Path.home().
    """
    return Path.home() / ".claude" / "skills" / "chain-of-command" / "SKILL.md"


def _strip_frontmatter(text: str) -> str:
    """Remove a leading YAML frontmatter block (--- ... ---) if present.

    Only strips when the very first line is a '---' fence with a matching
    closing fence; otherwise the text is returned unchanged.

    >>> _strip_frontmatter("---\\nname: x\\n---\\nbody")
    'body'
    >>> _strip_frontmatter("no frontmatter here")
    'no frontmatter here'
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1:]).lstrip("\n")
    # No closing fence: treat as no frontmatter and return unchanged.
    return text


def render() -> str:
    """The block to inject: ``DIGEST``, or "" when the feature is off.

    Returns "" when the skill file is absent (the dashboard toggle removed it),
    unreadable, or has no body. The file is only that switch: its text never
    goes into the block. The hook input is irrelevant here, so this takes no
    payload. Split out of main() so the combined SessionStart hook
    (``jacked.data.hooks.session_start``) can run this step in-process, in a
    fixed order, without a second stdin read.

    >>> render() in ("", DIGEST)
    True
    """
    try:
        skill_path = _skill_path()
        if not skill_path.exists():
            # Skill file removed via the dashboard toggle: stay silent.
            return ""
        raw = skill_path.read_text(encoding="utf-8")
    except Exception:
        # Permission, encoding, or any other read failure: never break startup.
        return ""

    return DIGEST if _strip_frontmatter(raw).strip() else ""


def main():
    """Inject the chain-of-command digest into session context via stdout.

    Reads stdin whole (never blocks; tolerates empty/invalid input). Inside a
    subagent (``jacked.subagent``) it prints nothing: the policy is for the
    main loop. If the skill file is absent or unreadable, prints nothing and
    exits 0.

    >>> callable(main)
    True
    """
    try:
        raw = sys.stdin.read()
        from jacked.subagent import is_subagent

        if is_subagent(json.loads(raw)):
            return
    except Exception:  # noqa: BLE001 -- unreadable input or a half-upgraded install: print the digest
        pass

    block = render()
    if block:
        print(block)


if __name__ == "__main__":
    main()
