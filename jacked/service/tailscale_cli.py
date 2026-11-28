"""Find and run the tailscale CLI.

Every jacked call to the tailscale CLI goes through :func:`run_tailscale`,
so each call finds the CLI the same way and has the same flags.
``jacked.service.bind`` re-exports these names.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys

from jacked.winproc import NO_WINDOW

TAILSCALE_CLI = "tailscale"


def _tailscale_install_paths() -> list[str]:
    """Where the Tailscale installers put the CLI, for a PATH that does not have it.

    The service PATH has system folders only
    (``jacked.service.environment._SAFE_PATHS``). On Windows the installer
    puts the CLI in Program Files, which is not on that PATH. On macOS the
    app binary is also the CLI (Tailscale's macOS CLI docs tell users to
    alias it), and an app with no CLI link is not on any PATH.
    """
    if sys.platform == "darwin":
        return ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles"), r"C:\Program Files"]
        return [ntpath.join(root, "Tailscale", "tailscale.exe") for root in roots if root]
    return []


def tailscale_program() -> str:
    """The tailscale CLI to run, in this order:

    1. PATH (``jacked.findbin.find_on_path``). The service PATH is the fixed
       ``_SAFE_PATHS``, with system folders only.
    2. The installer folder (:func:`_tailscale_install_paths`).
    3. The home folders of ``jacked.findbin.find_bin``. No Tailscale
       installer uses them, so they come last.

    With no CLI found, this gives the bare name, and the run fails with
    ``OSError``. The trust claim for step 2 differs by OS:

    - POSIX: ``jacked.findbin.trusted_path_refusal`` checks every folder of
      the path, and refuses a path that another user can change.
    - Windows: ``trusted_path_refusal`` checks nothing. The claim rests on
      the Program Files ACL (only an administrator can write there) and on
      the service launcher, which clears the environment
      (``service.environment``) and does not pass ``ProgramFiles``, so the
      service uses the literal ``C:\\Program Files``. ``jacked webux`` in a
      shell reads the user's own ``ProgramFiles``: the same user.
    """
    from jacked.findbin import find_bin, find_on_path, trusted_path_refusal

    found = find_on_path(TAILSCALE_CLI)
    if found:
        return found
    for path in _tailscale_install_paths():
        if os.path.isfile(path) and trusted_path_refusal(path) is None:
            return path
    return find_bin(TAILSCALE_CLI) or TAILSCALE_CLI


def run_tailscale(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Run ``tailscale <args>`` with a time limit and no console window.

    Raises ``OSError`` (no CLI) or ``subprocess.SubprocessError`` (time-out).
    """
    return subprocess.run(
        [tailscale_program(), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=NO_WINDOW,  # hidden console on Windows, no-op on POSIX
    )
