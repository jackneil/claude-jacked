"""Helpers for detecting shadowed legacy uv/pipx/pip installs."""

from __future__ import annotations

import os
from pathlib import Path

from jacked.findbin import find_bin


def detect_shadowed_legacy_install(native_bin: Path) -> str | None:
    """Return a user-friendly hint if another ``jacked`` binary shadows *native_bin*."""
    resolved = find_bin("jacked")
    if not resolved:
        return None
    try:
        if os.path.samefile(resolved, native_bin):
            return None
    except OSError:
        if os.path.normcase(os.path.realpath(resolved)) == os.path.normcase(os.path.realpath(native_bin)):
            return None
    return (
        f"Note: another `jacked` binary ({resolved}) currently appears ahead of {native_bin} on PATH. "
        "Run `uv tool uninstall claude-jacked` or adjust PATH so terminals use the native install."
    )
