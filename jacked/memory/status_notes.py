"""Warnings about how the memory vault is wired into ``~/.claude/settings.json``.

``jacked memory status`` and ``jacked install`` print these. They are plain
sentences with no markup: the caller escapes and colors them.
"""

from __future__ import annotations

from pathlib import Path

from jacked.memory import hooks_config, settings_io
from jacked.memory.migrate import REMEMBER_PLUGIN_ID


def remember_overlap_note(settings: object) -> str | None:
    """A note when the ``remember`` plugin is still on beside an enabled vault.

    The plugin and the vault each put a memory block into every session start
    and every compaction, so the same history is paid for twice (#411). Only an
    explicit ``true`` counts: a missing key is a plugin that was never
    installed, and ``false`` is one the user or the migration turned off.

    >>> on = {"enabledPlugins": {REMEMBER_PLUGIN_ID: True}}
    >>> remember_overlap_note(on).startswith("The remember plugin is still on")
    True
    >>> remember_overlap_note({"enabledPlugins": {REMEMBER_PLUGIN_ID: False}}) is None
    True
    >>> remember_overlap_note({"enabledPlugins": ["not", "a", "dict"]}) is None
    True
    >>> remember_overlap_note({}) is None
    True
    """
    plugins = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    if not isinstance(plugins, dict) or plugins.get(REMEMBER_PLUGIN_ID) is not True:
        return None
    return (
        "The remember plugin is still on beside the vault, so every session "
        "carries two memory blocks. Import its notes with `jacked memory "
        "migrate`, then turn it off with /plugins."
    )


def settings_notes(home: Path, enabled: bool) -> list[str]:
    """What ``settings.json`` says that the vault state does not, as sentences.

    Empty when the vault is disabled: a disabled vault has no hooks to check,
    and the remember plugin is then the only memory the sessions get.

    >>> import json, tempfile
    >>> settings_notes(Path("unused"), False)
    []
    >>> with tempfile.TemporaryDirectory() as tmp:
    ...     path = settings_io.settings_path(Path(tmp))
    ...     path.parent.mkdir(parents=True, exist_ok=True)
    ...     _ = path.write_text(json.dumps({"enabledPlugins": {REMEMBER_PLUGIN_ID: True}}))
    ...     notes = settings_notes(Path(tmp), True)
    >>> [note.split(" ")[0] for note in notes]
    ['enabled', 'The']
    """
    if not enabled:
        return []
    try:
        settings = settings_io.read_settings(settings_io.settings_path(home))
    except settings_io.SettingsUnreadableError:
        return ["settings.json is unreadable; cannot confirm the capture hook is installed"]
    notes = []
    # State says enabled but a hook is missing (a half-applied enable, or a
    # settings edit that dropped it): say so, or the user thinks capture runs.
    if not hooks_config.has_capture_entry(settings):
        notes.append(
            "enabled in state but the capture hook is not installed in "
            "settings.json (run jacked install or re-enable from the dashboard)"
        )
    elif not hooks_config.has_recall_entry(settings):
        notes.append(
            "capture hook installed but the recall hook is missing; the "
            "SessionStart brief will not inject (re-enable from the dashboard "
            "or run jacked memory init)"
        )
    overlap = remember_overlap_note(settings)
    if overlap:
        notes.append(overlap)
    return notes
