"""``jacked tests governor on|off|status``: the switch of the ``suite_governor`` hook.

The hook refuses a subagent's whole-suite test run (see
``jacked/data/hooks/suite_governor.py``). It is off until the user turns it
on. Turning it on writes two PreToolUse entries into ``~/.claude/settings.json``,
one for Bash and one for PowerShell. Each handler has an ``if`` condition
built from ``runners.HOOK_WORDS``, so Claude Code starts the hook process only
for a command that can start a test runner (about one shell call in twenty in
past subagents), not for every shell call. ``jacked install`` brings entries
that an older jacked wrote up to date. Hooks load when a session starts:
running sessions keep what they had until they restart.
"""

from __future__ import annotations

from pathlib import Path

import click

from jacked.testdiet.runners import HOOK_WORDS, SHELL_TOOLS

HOOK = "suite_governor"
#: One ``if`` condition per word. The hook decides; these only spare the process start.
PATTERNS = tuple(f"*{word}*" for word in HOOK_WORDS)


def entries(command: str) -> list[dict]:
    """The PreToolUse entries of the hook: one per shell tool, one handler per pattern.

    >>> found = entries('"/b/jacked" _hook suite_governor')
    >>> [e["matcher"] for e in found], found[1]["hooks"][0]["if"]
    (['Bash', 'PowerShell'], 'PowerShell(*pytest*)')
    """
    return [{"matcher": tool,
             "hooks": [{"type": "command", "if": f"{tool}({pattern})", "command": command, "timeout": 30}
                       for pattern in PATTERNS]}
            for tool in SHELL_TOOLS]


def state(settings: dict, command: str) -> str:
    """"on", "off", "partial" (some shell tool has no governor entry) or "stale" (not the entries of ``command``).

    >>> cmd = '"/b/jacked" _hook suite_governor'
    >>> state({}, cmd), state({"hooks": {"PreToolUse": entries(cmd)}}, cmd)
    ('off', 'on')
    >>> state({"hooks": {"PreToolUse": entries(cmd)[:1]}}, cmd), state({"hooks": {"PreToolUse": entries("old")}}, cmd)
    ('partial', 'off')
    >>> state({"hooks": {"PreToolUse": entries('"/old/jacked" _hook suite_governor')}}, cmd)
    'stale'
    """
    from jacked.hook_entries import names_hook

    found: dict[str, dict] = {}
    for entry in (settings.get("hooks") or {}).get("PreToolUse") or []:
        handlers = entry.get("hooks") if isinstance(entry, dict) else None
        if isinstance(handlers, list) and any(isinstance(h, dict) and names_hook(str(h.get("command", "")), HOOK)
                                              for h in handlers):
            found.setdefault(str(entry.get("matcher", "")), entry)
    if not found:
        return "off"
    if not set(SHELL_TOOLS) <= set(found):
        return "partial"
    want = {e["matcher"]: [(h["command"], h["if"]) for h in e["hooks"]] for e in entries(command)}
    have = {m: [(h.get("command"), h.get("if")) for h in found[m]["hooks"] if isinstance(h, dict)] for m in want}
    return "on" if have == want else "stale"


def _apply(settings: dict, enabled: bool, command: str) -> bool:
    """Turn the governor on or off in the settings dict. Return True when it changed."""
    from jacked.hook_entries import drop_entries, upsert_entry

    hooks = settings.setdefault("hooks", {})
    current = hooks.get("PreToolUse") or []
    if enabled:
        changed = False
        for entry in entries(command):
            current, one = upsert_entry(current, entry, HOOK)
            changed = changed or one
    else:
        current, changed = drop_entries(current, HOOK)
    if changed:
        hooks["PreToolUse"] = current
    return changed


def refresh(settings: dict) -> bool:
    """Bring the governor entries that an older jacked wrote up to date (``jacked install``). True when changed.

    A governor that is off, or that the user left on for one shell only, stays as it is.
    """
    from jacked.cli import _build_hook_command

    command = _build_hook_command(HOOK)
    return state(settings, command) == "stale" and _apply(settings, True, command)


def set_governor(settings_path: Path, enabled: bool) -> bool:
    """Turn the hook on or off in ``settings_path``. Return True when the file changed.

    Raises ``SettingsUnreadableError`` for a settings file that cannot be
    read; nothing is written then.
    """
    from jacked.cli import _build_hook_command
    from jacked.memory.settings_io import read_settings, write_settings

    settings = read_settings(settings_path)
    changed = _apply(settings, enabled, _build_hook_command(HOOK))
    if changed:
        write_settings(settings_path, settings)
    return changed


_LINES = {
    "on": "the suite governor is on: a subagent's whole-suite test run is refused with a reason",
    "off": "the suite governor is off",
    "partial": "the suite governor is on for one shell only: run jacked tests governor on, or off",
    "stale": "the suite governor is on, with entries from an older jacked: run jacked tests governor on",
}


@click.command(name="governor")
@click.argument("switch", type=click.Choice(["on", "off", "status"]))
def governor_command(switch):
    """Refuse a subagent's whole-suite test run (on), stop refusing (off), or show which (status).

    A subagent then runs the tests of its own change, and the main session
    runs the full suite once, at the end. The main session is never refused.
    New sessions pick up a change; running sessions keep their hooks.
    """
    from jacked.cli import _build_hook_command
    from jacked.memory.settings_io import SettingsUnreadableError, read_settings, settings_path
    from jacked.packs import jacked_home

    path = settings_path(jacked_home())
    try:
        if switch != "status":
            set_governor(path, switch == "on")
        now = state(read_settings(path), _build_hook_command(HOOK))
    except SettingsUnreadableError as exc:
        raise click.ClickException(f"{exc}; nothing was changed") from exc
    click.echo(_LINES[now] + ("; new sessions pick it up" if switch != "status" else ""))
