"""The command that ``jacked install`` writes for each hook into an agent's settings.

Claude Code, Codex and Antigravity run these commands from the session folder,
long after the install, so the program path must be absolute and must name the
install that wrote it. ``jacked.cli`` re-exports :func:`build_hook_command` as
``_build_hook_command`` for the callers that import it from there.
"""

from __future__ import annotations

import os
import shutil
import sys


def build_hook_command(hook_name: str) -> str:
    """Build the settings.json command for a jacked hook.

    Prefers the `jacked _hook <name>` shim (upgrade-safe via uv's stable
    binary path). Falls back to `{python} -I -m jacked _hook <name>` when
    `jacked` isn't on PATH (dev/editable installs). Never writes a bare
    site-packages path: that's the stale-path bug this exists to fix.

    A native bundle writes its own program, never a PATH hit: a uv copy that
    sits earlier on PATH would otherwise own every hook, and the migration
    tells the user to uninstall that copy (#427).
    """
    from jacked.findbin import find_bin
    from jacked.native_update.bundle import detect_native_bundle

    bundle = detect_native_bundle()
    if bundle is not None:
        return f"{native_program(bundle)} _hook {hook_name}"

    jacked_bin = find_bin("jacked")
    if jacked_bin:
        return f'"{jacked_bin}" _hook {hook_name}'

    # Fallback for dev/editable without the shim on PATH. -I: a session in a
    # claude-jacked checkout must not import that checkout's jacked/ (#392).
    python_exe = sys.executable or shutil.which("python3") or shutil.which("python")
    if python_exe:
        python_exe = os.path.abspath(python_exe)
    return f'"{python_exe}" -I -m jacked _hook {hook_name}'


def native_program(bundle) -> str:
    """The quoted program a native bundle writes into a persisted command.

    Windows and macOS launchers live outside the version folders. On Linux
    ``cli_bin`` sits inside ``versions/<v>/`` (the launcher resolves its folder
    with ``pwd -P``), and the updater prunes all but two versions, so the
    stable ``current`` link is preferred. A bundle without its launcher runs
    its own interpreter, isolated.

    >>> from pathlib import Path
    >>> from types import SimpleNamespace
    >>> native_program(SimpleNamespace(platform="windows-x64", cli_bin=None,
    ...     install_root=Path("/nowhere"), python_exe="/rt/python.exe"))
    '"/rt/python.exe" -I -m jacked'
    """
    if bundle.platform.startswith("linux"):
        stable = bundle.install_root / "current" / "bin" / "jacked"
        if stable.is_file():
            return f'"{stable.absolute()}"'
    if bundle.cli_bin is not None:
        return f'"{bundle.cli_bin.absolute()}"'
    return f'"{bundle.python_exe}" -I -m jacked'
