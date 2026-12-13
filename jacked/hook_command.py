"""The command that ``jacked install`` writes for each hook into an agent's settings.

Claude Code, Codex and Antigravity run these commands from the session folder,
long after the install, so the program path must be absolute and must name the
install that wrote it. ``jacked.cli`` re-exports :func:`build_hook_command` as
``_build_hook_command`` for the callers that import it from there.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def build_hook_command(hook_name: str) -> str:
    """Build the settings.json command for a jacked hook.

    Prefers the `jacked _hook <name>` shim (upgrade-safe via uv's stable
    binary path). Falls back to `{python} -m jacked _hook <name>` when
    `jacked` isn't on PATH (dev/editable installs). Never writes a bare
    site-packages path — that's the stale-path bug this exists to fix.

    A native bundle writes its own launcher, never a PATH hit: a uv copy that
    sits earlier on PATH would otherwise own every hook, and the migration
    tells the user to uninstall that copy (#427).
    """
    from jacked.findbin import find_bin
    from jacked.native_update.bundle import detect_native_bundle

    own_cli = getattr(detect_native_bundle(), "cli_bin", None)
    if own_cli is not None and Path(own_cli).is_file():
        return f'"{Path(own_cli).absolute()}" _hook {hook_name}'

    jacked_bin = find_bin("jacked")
    if jacked_bin:
        return f'"{jacked_bin}" _hook {hook_name}'

    # Fallback for dev/editable without the shim on PATH.
    python_exe = sys.executable or shutil.which("python3") or shutil.which("python")
    return f'"{python_exe}" -m jacked _hook {hook_name}'
