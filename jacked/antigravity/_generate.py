"""Artifact generation helpers for Google Antigravity (~/.gemini & ~/.agents)."""

from __future__ import annotations

import re
from pathlib import Path

from jacked.codex._generate import _command_skill_md

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
_SKIP_KEYS = ("model:", "tools:")

_ANTIGRAVITY_ADAPTER = """\
## Antigravity runtime adapter (managed by `jacked install`)

The behaviors above and the jacked skills in ~/.agents/skills were authored for Claude Code. Running under Google Antigravity, map Claude vocabulary to your native equivalents:

- Slash commands are skills here: a reference to `/dcr`, `/qa`, `/pr`, etc. means the same-name skill in ~/.agents/skills.
- Subagent delegation (`Task tool` / `Agent tool` / `subagent_type: "..."`): use Antigravity's native `invoke_subagent` tool. Custom agent definitions live in ~/.gemini/config/agents/*.md.
- Claude model dispatch (`model: "opus"`, `"fable"`, `"sonnet"`, `"haiku"`) does not apply: pick your appropriate Antigravity model for complexity.
- Browser tooling: MCP servers come from ~/.gemini/config/mcp_config.json (`chrome-devtools` is registered there).
- File references to ~/.claude/skills/<name>/SKILL.md (or ~/.claude/commands/<name>.md): the same content ships at ~/.agents/skills/<name>/SKILL.md.
- Lifecycle hooks live in ~/.gemini/config/hooks.json; project/user instructions live in GEMINI.md (~/.gemini/GEMINI.md globally).
- Where a rule or skill mentions CLAUDE.md, your instruction file is GEMINI.md.
"""


def antigravity_rules_body(text: str) -> str:
    """Adapt Claude-authored behavioral rules for Antigravity ``GEMINI.md``."""
    body = text.replace("CLAUDE.md", "GEMINI.md")
    body = body.replace("`GEMINI.md`, `GEMINI.md`", "`GEMINI.md`")
    body = body.replace("GEMINI.md, GEMINI.md", "GEMINI.md")
    return body.rstrip("\n") + "\n\n" + _ANTIGRAVITY_ADAPTER


def antigravity_agent_md(src_path: Path) -> str:
    """Render a jacked agent markdown file for ``~/.gemini/config/agents/``.

    Strips Claude-specific ``model`` and ``tools`` frontmatter keys while
    preserving ``name``, ``description``, and the instruction body verbatim.
    """
    raw = src_path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        return raw.rstrip("\n") + "\n"

    fm_lines = match.group(1).splitlines()
    kept: list[str] = []
    skipping_indented = False
    for line in fm_lines:
        stripped = line.lstrip()
        is_indented = len(line) > len(stripped) and stripped != ""
        if skipping_indented:
            if is_indented or stripped.startswith("-"):
                continue
            skipping_indented = False
        if any(stripped.lower().startswith(k) for k in _SKIP_KEYS):
            skipping_indented = True
            continue
        kept.append(line)

    body = raw[match.end() :].lstrip("\r\n")
    if not kept:
        return body.rstrip("\n") + "\n"
    return "---\n" + "\n".join(kept) + "\n---\n\n" + body.rstrip("\n") + "\n"


def command_to_antigravity_skill(cmd_path: Path) -> str:
    """Render a jacked command ``.md`` file as a canonical ``SKILL.md``."""
    return _command_skill_md(cmd_path)
