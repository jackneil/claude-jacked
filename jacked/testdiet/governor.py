"""``jacked tests governor on|off|status``: the switch of the ``suite_governor`` hook.

The hook refuses a subagent's whole-suite test run (see
``jacked/data/hooks/suite_governor.py``). It is off until the user turns it
on. Turning it on writes two PreToolUse entries into ``~/.claude/settings.json``,
one for Bash and one for PowerShell. Each handler has an ``if`` condition per
runner, so Claude Code starts the hook process only for a command that names a
test runner (about one shell call in twenty in past subagents), not for every
shell call. Hooks load when a session starts: running sessions keep what they
had until they restart.
"""

from __future__ import annotations

from pathlib import Path

import click

HOOK = "suite_governor"
TOOLS = ("Bash", "PowerShell")
#: One ``if`` condition per runner. The hook decides; these only spare the process start.
PATTERNS = ("*pytest*", "*py.test*", "*vitest*", "*jest*", "*npm test*", "*npm run test*", "*pnpm test*",
            "*pnpm run test*", "*yarn test*", "*bun test*", "*go test*", "*cargo test*", "*cargo nextest*",
            "*playwright test*")


def entries(command: str) -> list[dict]:
    """The PreToolUse entries of the hook: one per shell tool, one handler per runner pattern.

    >>> found = entries('"/b/jacked" _hook suite_governor')
    >>> [e["matcher"] for e in found], found[1]["hooks"][0]["if"]
    (['Bash', 'PowerShell'], 'PowerShell(*pytest*)')
    """
    return [{"matcher": tool,
             "hooks": [{"type": "command", "if": f"{tool}({pattern})", "command": command, "timeout": 30}
                       for pattern in PATTERNS]}
            for tool in TOOLS]


def is_on(settings: dict) -> bool:
    """True when the settings hold a governor entry for each shell tool."""
    from jacked.hook_entries import names_hook

    found = set()
    for entry in (settings.get("hooks") or {}).get("PreToolUse") or []:
        handlers = entry.get("hooks") if isinstance(entry, dict) else None
        if handlers and all(isinstance(h, dict) and names_hook(str(h.get("command", "")), HOOK)
                            for h in handlers):
            found.add(entry.get("matcher"))
    return found >= set(TOOLS)


def set_governor(settings_path: Path, enabled: bool) -> bool:
    """Turn the hook on or off in ``settings_path``. Return True when the file changed.

    Raises ``SettingsUnreadableError`` for a settings file that cannot be
    read; nothing is written then.
    """
    from jacked.cli import _build_hook_command
    from jacked.hook_entries import drop_entries, upsert_entry
    from jacked.memory.settings_io import read_settings, write_settings

    settings = read_settings(settings_path)
    hooks = settings.setdefault("hooks", {})
    current = hooks.get("PreToolUse") or []
    if enabled:
        changed = False
        for entry in entries(_build_hook_command(HOOK)):
            current, one = upsert_entry(current, entry, HOOK)
            changed = changed or one
    else:
        current, changed = drop_entries(current, HOOK)
    if changed:
        hooks["PreToolUse"] = current
        write_settings(settings_path, settings)
    return changed


@click.command(name="governor")
@click.argument("state", type=click.Choice(["on", "off", "status"]))
def governor_command(state):
    """Refuse a subagent's whole-suite test run (on), stop refusing (off), or show which (status).

    A subagent then runs the tests of its own change, and the main session
    runs the full suite once, at the end. The main session is never refused.
    New sessions pick up a change; running sessions keep their hooks.
    """
    from jacked.memory.settings_io import SettingsUnreadableError, read_settings, settings_path

    path = settings_path(Path.home())
    try:
        if state == "status":
            on = is_on(read_settings(path))
        else:
            set_governor(path, state == "on")
            on = state == "on"
    except SettingsUnreadableError as exc:
        raise click.ClickException(f"{exc}; nothing was changed") from exc
    click.echo("the suite governor is on: a subagent's whole-suite test run is refused with a reason"
               if on else "the suite governor is off")
